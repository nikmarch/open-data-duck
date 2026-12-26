cmake_minimum_required(VERSION 3.5)

set(TARGET_NAME open_data_duck)

set(EXTENSION_NAME ${TARGET_NAME}_extension)
set(LOADABLE_EXTENSION_NAME ${TARGET_NAME}_loadable_extension)

project(${TARGET_NAME})

set(CMAKE_CXX_STANDARD
    "17"
    CACHE STRING "C++ standard to enforce")
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include_directories(src/include)

set(EXTENSION_SOURCES src/open_data_duck_extension.cpp
                      src/source_sql_policy.cpp
                      src/source_sql_sandbox.cpp)

# Test builds only: registers `odd_test_skip_sql_policy`, which bypasses the source SQL guard
# so sqllogictests can prove the isolated discovery instance on its own. Never set this for
# a distributed artifact.
option(ODD_TEST_HOOKS "Compile Open Data Duck test-only hooks" OFF)

build_static_extension(${TARGET_NAME} ${EXTENSION_SOURCES})
build_loadable_extension(${TARGET_NAME} "" ${EXTENSION_SOURCES})

if(ODD_TEST_HOOKS)
  target_compile_definitions(${EXTENSION_NAME} PRIVATE ODD_TEST_HOOKS=1)
  target_compile_definitions(${LOADABLE_EXTENSION_NAME} PRIVATE ODD_TEST_HOOKS=1)
endif()

install(
  TARGETS ${EXTENSION_NAME}
  EXPORT "${DUCKDB_EXPORT_SET}"
  LIBRARY DESTINATION "${INSTALL_LIB_DIR}"
  ARCHIVE DESTINATION "${INSTALL_LIB_DIR}")
