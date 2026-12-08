(() => {
  const sleep = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));

  const terminal = document.querySelector('[data-demo-events]');
  if (!terminal) {
    return;
  }

  const output = terminal.querySelector('[data-demo-output]');
  const runButton = terminal.querySelector('[data-demo-run]');
  const skipButton = terminal.querySelector('[data-demo-skip]');
  const speedInput = terminal.querySelector('[data-demo-speed]');
  const status = terminal.querySelector('[data-demo-status]');
  const eventsUrl = terminal.getAttribute('data-demo-events');
  let abortReplay = false;

  const append = (text, className = '') => {
    const span = document.createElement('span');
    if (className) {
      span.className = className;
    }
    span.textContent = text;
    output.appendChild(span);
    output.scrollTop = output.scrollHeight;
  };

  const appendLine = (text = '', className = '') => append(`${text}\n`, className);

  const delay = async (runtimeMs) => {
    const multiplier = Number.parseFloat(speedInput?.value || '1') || 1;
    const waitMs = Math.round(runtimeMs / multiplier);
    if (waitMs > 0) {
      await sleep(waitMs);
    }
  };

  const commandText = (event) => `${event.prompt || 'D'} ${event.command}`;

  const renderStatic = (events) => {
    output.textContent = '';
    for (const event of events) {
      appendLine(commandText(event), 'terminal-command');
      if (event.runtimeMs > 0) {
        appendLine(`-- recorded runtime: ${(event.runtimeMs / 1000).toFixed(2)}s`, 'terminal-runtime');
      }
      for (const line of event.output || []) {
        appendLine(line, 'terminal-output');
      }
      appendLine();
    }
  };

  const replay = async (events, { skipDelays = false } = {}) => {
    abortReplay = false;
    output.textContent = '';
    runButton.disabled = true;
    skipButton.disabled = true;
    status.textContent = skipDelays ? 'Rendering full recorded transcript.' : 'Replaying with recorded query waits.';

    for (const event of events) {
      if (abortReplay) {
        break;
      }
      appendLine(commandText(event), 'terminal-command');
      if (event.runtimeMs > 0) {
        appendLine(`-- recorded runtime: ${(event.runtimeMs / 1000).toFixed(2)}s`, 'terminal-runtime');
      }
      if (!skipDelays) {
        await delay(event.runtimeMs || 0);
      }
      for (const line of event.output || []) {
        appendLine(line, 'terminal-output');
      }
      appendLine();
      if (!skipDelays) {
        await delay(220);
      }
    }

    runButton.disabled = false;
    skipButton.disabled = false;
    status.textContent = abortReplay ? 'Replay stopped.' : 'Replay complete. Timings are from the recorded smoke query.';
  };

  const init = async () => {
    try {
      const response = await fetch(eventsUrl, { cache: 'no-store' });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      const events = data.events || [];
      renderStatic(events);
      status.textContent = 'Ready. Browser replay only; SQL already ran in DuckDB.';
      runButton.addEventListener('click', () => replay(events));
      skipButton.addEventListener('click', () => replay(events, { skipDelays: true }));
    } catch (error) {
      status.textContent = `Could not load recorded replay: ${error.message}`;
      runButton.disabled = true;
      skipButton.disabled = true;
    }
  };

  window.addEventListener('beforeunload', () => {
    abortReplay = true;
  });
  init();
})();
