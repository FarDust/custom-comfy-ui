"use strict";

const { readFileSync, write } = require("node:fs");
const { resolve } = require("node:path");
const { isMainThread, Worker, workerData } = require("node:worker_threads");

function observe() {
  const { Session } = require("node:inspector");
  const session = new Session();
  try {
    session.connectToMainThread();
  } catch {
    return;
  }
  let writing = false;
  function send(fields) {
    if (writing) return;
    writing = true;
    // Write through the already-open descriptor from the unreferenced worker.
    // Drop later records while this write is pending.
    write(2, fields.join(" ") + "\n", () => { writing = false; });
  }
  send(["NCC_FRONTEND_V8_OBSERVER", process.pid]);

  const deadline = Date.now() + 475_000;
  const stop = setTimeout(() => {
    clearInterval(interval);
    session.disconnect();
  }, 475_000);
  let pending = false;
  let samples = 0;
  const interval = setInterval(() => {
    if (pending || Date.now() >= deadline || samples >= 475) return;
    pending = true;
    try {
      session.post("Runtime.getHeapUsage", (error, usage) => {
        pending = false;
        if (error || !usage || Date.now() >= deadline) return;
        try {
          const anon = readFileSync("/sys/fs/cgroup/memory.stat", "utf8").match(/^anon (\d+)$/m);
          if (!anon) return;
          const sizes = [
            usage.usedSize, usage.totalSize, usage.embedderHeapUsedSize, usage.backingStorageSize,
            process.memoryUsage.rss(),
            Number(readFileSync("/sys/fs/cgroup/memory.current", "utf8").trim()),
            Number(anon[1]),
          ];
          if (sizes.every(size => Number.isSafeInteger(size) && size >= 0 && size < 1e12)) {
            samples += 1;
            send(["NCC_FRONTEND_V8_USAGE", process.pid, ...sizes]);
          }
        } catch {
          // A missing cgroup sample has no numeric receipt.
        }
      });
    } catch {
      clearInterval(interval);
      clearTimeout(stop);
      try { session.disconnect(); } catch { /* Advisory only. */ }
    }
  }, 1_000);
}

if (!isMainThread && workerData === "app-mode-v8-observer") {
  observe();
} else if (isMainThread && process.cwd() === "/output/frontend" &&
           resolve(process.argv[1] ?? "") === "/output/frontend/scripts/vue-tsc-native.ts") {
  // The pinned Node process is the only runtime that can sample its V8 isolate.
  // This session opens no inspector listener or remote transport.
  try {
    const worker = new Worker(__filename, { execArgv: [], env: {}, workerData: "app-mode-v8-observer" });
    worker.on("error", () => {});
    worker.unref();
  } catch {
    // The compiler keeps its original exit behavior if observation is unavailable.
  }
}
