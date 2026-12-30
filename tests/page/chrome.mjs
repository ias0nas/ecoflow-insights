// A real Chrome without a window, through its debugging port. Needs no packages.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// complain gets everything the browser complains about, such as an error or something the page's own security rules do not allow
export async function openChrome(chrome, complain) {
  const profile = mkdtempSync(join(tmpdir(), "page-test-"));
  const options = ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run", "--disable-gpu",
    "--use-mock-keychain", "--password-store=basic", // or it asks for the keychain of whoever runs this
     ...(process.env.CI ? ["--no-sandbox"] : []), "about:blank"];
  const browser = spawn(chrome, options, { stdio: ["ignore", "ignore", "pipe"] });
  const ended = new Promise((resolve) => browser.once("exit", resolve));
  const close = async () => {
    browser.kill();
    await ended;
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  };
  try {
    // Chrome says where it listens
    const address = await new Promise((resolve, reject) => {
      let said = "";
      browser.stderr.on("data", (data) => {
        said += data;
        const found = said.match(/DevTools listening on (ws:\S+)/);
        if (found) resolve(found[1]);
      });
      ended.then(() => reject(new Error(`Chrome did not start: ${said}`)));
      setTimeout(() => reject(new Error(`Chrome did not start within 30 seconds: ${said}`)), 30000).unref();
    });
    let page;
    for (let i = 0; i < 100 && !page; i++) {
      page = (await (await fetch(`http://${new URL(address).host}/json`)).json()).find(({ type }) => type === "page");
      if (!page) await wait(100);
    }
    const socket = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => Object.assign(socket, { onopen: resolve, onerror: () => reject(new Error("Chrome does not answer")) }));

    // Each message to it gets an answer with the same number
    const answers = new Map();
    let number = 0;
    socket.onmessage = ({ data }) => {
      const { id, method, params, result, error } = JSON.parse(data);
      if (id) answers.get(id)(result ?? { failed: error.message });
      else if (method === "Runtime.exceptionThrown") complain(params.exceptionDetails.exception?.description ?? params.exceptionDetails.text);
      else if (method === "Log.entryAdded") complain(`${params.entry.text} ${params.entry.url ?? ""}`);
      else if (method === "Runtime.consoleAPICalled") complain(params.args.map(({ value }) => value).join(" "));
    };
    const send = (method, params = {}) => new Promise((resolve) => {
      answers.set(++number, resolve);
      socket.send(JSON.stringify({ id: number, method, params }));
    });
    const run = async (code) => {
      const { result, exceptionDetails, failed } = await send("Runtime.evaluate", { expression: code, returnByValue: true, awaitPromise: true });
      if (failed || exceptionDetails) throw new Error(`${failed ?? exceptionDetails.exception?.description} in ${code}`);
      return result.value;
    };
    // While a page is being replaced by another one there is no answer, which only means "not yet"
    const until = async (code) => {
      for (let i = 0; i < 100; i++) {
        if (await run(code).catch(() => false)) return true;
        await wait(100);
      }
      return false;
    };
    for (const domain of ["Runtime", "Page", "Log"]) await send(`${domain}.enable`);
    await send("Emulation.setFocusEmulationEnabled", { enabled: true });
    const show = async (width, height, scheme) => {
      await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
      await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: scheme }, { name: "prefers-reduced-motion", value: "reduce" }] });
    };
    return { send, run, until, show, close };
  } catch (error) {
    await close();
    throw error;
  }
}
export const visible = (query) => `Boolean(document.querySelector(${JSON.stringify(query)})?.checkVisibility())`;
