"use strict";

const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");
const { spawn } = require("child_process");

const root = path.resolve(__dirname, "..");

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  return candidates.find((candidate) => fs.existsSync(candidate));
}

function serve() {
  const server = http.createServer((req, res) => {
    const pathname = decodeURIComponent(new URL(req.url, "http://127.0.0.1").pathname);
    const relative = pathname.replace(/^\/+/, "");
    const file = path.resolve(root, relative);
    if (file !== root && !file.startsWith(root + path.sep)) {
      res.writeHead(403);
      res.end();
      return;
    }
    fs.readFile(file, (error, data) => {
      if (error) {
        res.writeHead(404);
        res.end("missing");
        return;
      }
      const type = file.endsWith(".js") ? "text/javascript; charset=utf-8" : "text/html; charset=utf-8";
      res.writeHead(200, { "Content-Type": type, "Cache-Control": "no-store" });
      res.end(data);
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve(server));
  });
}

function getJson(url) {
  return new Promise((resolve, reject) => {
    const request = http.get(url, (res) => {
      let body = "";
      res.on("data", (chunk) => {
        body += chunk;
      });
      res.on("end", () => {
        try {
          resolve(JSON.parse(body));
        } catch (error) {
          reject(error);
        }
      });
    });
    request.on("error", reject);
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function main() {
  const chromePath = findChrome();
  if (!chromePath) throw new Error("Chrome is not available");
  if (typeof WebSocket !== "function") throw new Error("WebSocket is not available");

  const server = await serve();
  const port = server.address().port;
  const userData = fs.mkdtempSync(path.join(os.tmpdir(), "ad-photo-advance-"));
  const debugPort = 9400 + Math.floor(Math.random() * 500);
  const chrome = spawn(chromePath, [
    "--headless=new",
    "--disable-gpu",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    `--remote-debugging-port=${debugPort}`,
    `--user-data-dir=${userData}`,
    `http://127.0.0.1:${port}/tests/ad_photo_advance.html`,
  ], { stdio: ["ignore", "ignore", "pipe"] });
  let chromeLog = "";
  chrome.stderr.on("data", (chunk) => {
    chromeLog += chunk.toString();
  });

  try {
    let wsUrl = "";
    for (let attempt = 0; attempt < 50 && !wsUrl; attempt += 1) {
      try {
        const tabs = await getJson(`http://127.0.0.1:${debugPort}/json`);
        const page = (tabs || []).find((tab) => tab.type === "page" && tab.webSocketDebuggerUrl);
        if (page) wsUrl = page.webSocketDebuggerUrl;
      } catch (_error) {
        wsUrl = "";
      }
      if (!wsUrl) await sleep(100);
    }
    if (!wsUrl) throw new Error("Chrome did not open the readings page\n" + chromeLog);

    const ws = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve);
      ws.addEventListener("error", () => reject(new Error("Chrome debugger connection failed")));
    });
    let messageId = 0;
    const pending = new Map();
    ws.addEventListener("message", (event) => {
      const message = JSON.parse(event.data);
      if (message.id && pending.has(message.id)) {
        pending.get(message.id)(message);
        pending.delete(message.id);
      }
    });
    function send(method, params) {
      const id = messageId + 1;
      messageId = id;
      return new Promise((resolve) => {
        pending.set(id, resolve);
        ws.send(JSON.stringify({ id, method, params }));
      });
    }

    await send("Runtime.enable");
    let raw = "";
    for (let attempt = 0; attempt < 80 && !raw; attempt += 1) {
      const evaluated = await send("Runtime.evaluate", {
        expression: "document.getElementById('result') && document.getElementById('result').textContent",
        returnByValue: true,
      });
      raw = evaluated.result && evaluated.result.result && evaluated.result.result.value;
      if (!raw) await sleep(100);
    }
    ws.close();
    if (!raw) throw new Error("The readings page did not finish\n" + chromeLog);
    const result = JSON.parse(raw);
    if (!result.ok) throw new Error(result.error || "photo advance failed");
    console.log(result.summary);
  } finally {
    if (chrome.exitCode === null && chrome.signalCode === null) {
      chrome.kill("SIGKILL");
      await new Promise((resolve) => {
        chrome.once("exit", resolve);
        setTimeout(resolve, 1000);
      });
    }
    server.close();
    for (let attempt = 0; attempt < 5; attempt += 1) {
      try {
        fs.rmSync(userData, { recursive: true, force: true, maxRetries: 3, retryDelay: 50 });
        break;
      } catch (_error) {
        await sleep(100);
      }
    }
  }
}

main().catch((error) => {
  console.error(error && error.stack ? error.stack : error);
  process.exit(1);
});
