#include "source_sql_sandbox.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/local_file_system.hpp"
#include "duckdb/common/memory_mapped_file.hpp"
#include "duckdb/common/multi_file/multi_file_list.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/virtual_file_system.hpp"
#include "duckdb/main/config.hpp"
#include "duckdb/main/database.hpp"
#include "duckdb/storage/object_cache.hpp"

namespace duckdb {

//! The local file system of the isolated instance. DuckDB's `disabled_filesystems` switch is
//! all-or-nothing, and httpfs reads the system CA bundle through the database file system, so a
//! fully disabled local file system cannot open any https:// URL. This one allows exactly the
//! read-only opens that remote readers need - the CA bundle candidates and `.duckdb_extension`
//! files - and refuses everything else: every write, every directory listing, every glob, and any
//! other local path.
class SandboxLocalFileSystem : public LocalFileSystem {
public:
	explicit SandboxLocalFileSystem(vector<string> readable_files) : readable_files(std::move(readable_files)) {
	}

	unique_ptr<FileHandle> OpenFile(const string &path, FileOpenFlags flags,
	                                optional_ptr<FileOpener> opener = nullptr) override {
		Check(path, flags);
		return LocalFileSystem::OpenFile(path, flags, opener);
	}

	unique_ptr<MemoryMappedFile> MemoryMapFile(const OpenFileInfo &path, FileOpenFlags flags, const MMapOptions &options,
	                                           optional_ptr<FileOpener> opener = nullptr) override {
		Check(path.path, flags);
		return LocalFileSystem::MemoryMapFile(path, flags, options, opener);
	}

	bool FileExists(const string &filename, optional_ptr<FileOpener> opener = nullptr) override {
		if (!SourceSqlSandbox::IsReadableLocalPath(filename, readable_files)) {
			// Hidden, not refused: the caller may be probing a list of candidates.
			return false;
		}
		return LocalFileSystem::FileExists(filename, opener);
	}

	bool DirectoryExists(const string &directory, optional_ptr<FileOpener> opener = nullptr) override {
		return false;
	}

	bool IsPipe(const string &filename, optional_ptr<FileOpener> opener = nullptr) override {
		return false;
	}

	void CreateDirectory(const string &directory, optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(directory);
	}

	bool CreateDirectoryExtended(const string &directory, const CreateDirectoryOptions &options,
	                             optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(directory);
	}

	void CreateDirectoriesRecursive(const string &path, optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(path);
	}

	void RemoveDirectory(const string &directory, optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(directory);
	}

	bool RemoveDirectoryExtended(const string &directory, const RemoveDirectoryOptions &options,
	                             optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(directory);
	}

	void MoveFile(const string &source, const string &target, optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(source);
	}

	void RemoveFile(const string &filename, optional_ptr<FileOpener> opener = nullptr) override {
		Refuse(filename);
	}

	std::string GetName() const override {
		return "SandboxLocalFileSystem";
	}

protected:
	bool ListFilesExtended(const string &directory, const std::function<void(OpenFileInfo &info)> &callback,
	                       optional_ptr<FileOpener> opener) override {
		Refuse(directory);
	}

	unique_ptr<MultiFileList> GlobFilesExtended(const string &path, const FileGlobInput &input,
	                                            optional_ptr<FileOpener> opener) override {
		Refuse(path);
	}

private:
	void Check(const string &path, const FileOpenFlags &flags) const {
		if (flags.OpenForWriting() || !SourceSqlSandbox::IsReadableLocalPath(path, readable_files)) {
			Refuse(path);
		}
	}

	[[noreturn]] static void Refuse(const string &path) {
		throw PermissionException("open_data_duck: source SQL runs in an isolated instance that cannot access local "
		                          "path '%s'",
		                          path);
	}

	vector<string> readable_files;
};

bool SourceSqlSandbox::IsReadableLocalPath(const string &path, const vector<string> &readable_files) {
	if (StringUtil::Contains(path, "..")) {
		return false;
	}
	if (StringUtil::EndsWith(path, ".duckdb_extension") || StringUtil::EndsWith(path, ".duckdb_extension.info")) {
		return true;
	}
	for (auto &file : readable_files) {
		if (path == file) {
			return true;
		}
	}
	return false;
}

//! The CA bundle locations httpfs probes (duckdb-httpfs `httpfs_certificates.cpp`), plus the
//! caller's own `ca_cert_file` when set. Read-only, by exact path.
static vector<string> ReadableLocalFiles(ClientContext &caller) {
	vector<string> files = {"/etc/ssl/certs/ca-certificates.crt", "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
	                        "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem"};
	Value ca_cert_file;
	if (caller.TryGetCurrentSetting(Identifier("ca_cert_file"), ca_cert_file) && !ca_cert_file.IsNull() &&
	    !ca_cert_file.ToString().empty()) {
		files.push_back(ca_cert_file.ToString());
	}
	return files;
}

//! Caller settings the isolated instance starts with. Only what remote readers need to reach the
//! same hosts the caller can: where extensions are installed and how HTTP(S) leaves the machine.
//! Nothing about the caller's data, secrets or variables.
static const char *CARRIED_SETTINGS[] = {"extension_directory",
                                         "allow_unsigned_extensions",
                                         "allow_community_extensions",
                                         "allow_extensions_metadata_mismatch",
                                         "custom_extension_repository",
                                         "ca_cert_file",
                                         "enable_server_cert_verification",
                                         "http_proxy",
                                         "http_proxy_username",
                                         "http_proxy_password",
                                         "home_directory"};

static void CarrySetting(ClientContext &caller, DBConfig &config, const char *name) {
	Value value;
	auto setting = Identifier(name);
	auto option = DBConfig::GetOptionByName(setting);
	if (!option) {
		// Core settings only; an extension-provided one (ca_cert_file lives in httpfs on some
		// builds) is unknown to a fresh instance and would make startup fail.
		ExtensionOption extension_option;
		if (!DBConfig::GetConfig(caller).TryGetExtensionOption(setting, extension_option)) {
			return;
		}
		return;
	}
	Value user_value;
	auto index = DBConfig::GetConfig(caller).TryGetSettingIndex(setting, option);
	if (!index.IsValid() || !DBConfig::GetConfig(caller).TryGetCurrentUserSetting(index.GetIndex(), user_value)) {
		// Not set by the caller: the sandbox keeps the DuckDB default too.
		return;
	}
	config.SetOptionByName(setting, user_value);
}

SourceSqlSandbox::SourceSqlSandbox(ClientContext &caller) {
	DBConfig config;
	config.options.use_temporary_directory = false;
	config.options.maximum_threads = 1;
	// The caller's statically linked extensions (core_functions, json, parquet, and httpfs when
	// the binary links it) load from memory at startup; nothing is read from disk for them.
	config.linked_extensions = DBConfig::GetConfig(caller).linked_extensions;
	config.file_system = make_uniq<VirtualFileSystem>(make_uniq<SandboxLocalFileSystem>(ReadableLocalFiles(caller)));
	config.SetOptionByName("autoload_known_extensions", Value::BOOLEAN(false));
	config.SetOptionByName("autoinstall_known_extensions", Value::BOOLEAN(false));
	config.SetOptionByName("allow_persistent_secrets", Value::BOOLEAN(false));
	for (auto name : CARRIED_SETTINGS) {
		CarrySetting(caller, config, name);
	}
	db = make_uniq<DuckDB>(nullptr, &config);

	// Lock the configuration. RunSourceControlledSql still sets the session-local
	// `force_download` for sources that declare discovery.force_download; nothing else may change.
	Connection connection(*db);
	auto result = connection.Query("SET allowed_configs = ['force_download']");
	if (result->HasError()) {
		throw InvalidInputException("open_data_duck: could not configure the source SQL sandbox: %s",
		                            result->GetError());
	}
	result = connection.Query("SET lock_configuration = true");
	if (result->HasError()) {
		throw InvalidInputException("open_data_duck: could not lock the source SQL sandbox: %s", result->GetError());
	}
}

//! ObjectCache entry that owns the sandbox for one caller database.
struct SourceSqlSandboxCacheEntry : public ObjectCacheEntry {
	explicit SourceSqlSandboxCacheEntry(ClientContext &caller) : sandbox(new SourceSqlSandbox(caller)) {
	}

	static string ObjectType() {
		return "open_data_duck_source_sql_sandbox";
	}

	string GetObjectType() override {
		return ObjectType();
	}

	optional_idx GetEstimatedCacheMemory() const override {
		// Not evictable: an evicted sandbox would be rebuilt on the next discovery, paying
		// startup and extension loads again for no memory gain worth the name.
		return optional_idx();
	}

	unique_ptr<SourceSqlSandbox> sandbox;
};

SourceSqlSandbox &SourceSqlSandbox::Get(ClientContext &caller) {
	auto &cache = ObjectCache::GetObjectCache(caller);
	auto entry = cache.GetOrCreate<SourceSqlSandboxCacheEntry>(SourceSqlSandboxCacheEntry::ObjectType(), caller);
	if (!entry) {
		throw InternalException("open_data_duck: source SQL sandbox cache entry has an unexpected type");
	}
	return *entry->sandbox;
}

unique_ptr<Connection> SourceSqlSandbox::Connect() {
	return make_uniq<Connection>(*db);
}

DatabaseInstance &SourceSqlSandbox::GetDatabase() {
	return *db->instance;
}

bool SourceSqlSandbox::ExtensionIsLoaded(const string &extension_name) {
	return db->instance->ExtensionIsLoaded(extension_name);
}

} // namespace duckdb
