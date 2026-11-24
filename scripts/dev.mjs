import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { config as loadEnv } from "dotenv";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
// Existing terminal variables take precedence; values are never logged.
loadEnv({ path: join(root, ".env"), override: false, quiet: true });
const windows = process.platform === "win32";
const localPython = join(root, ".venv", windows ? "Scripts/python.exe" : "bin/python");
const python = existsSync(localPython) ? localPython : windows ? "python" : "python3";
const args = ["-m", "uvicorn", "app.main:app", ...process.argv.slice(2)];

const child = spawn(python, args, {
  cwd: root,
  stdio: "inherit",
  windowsHide: false,
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    if (!child.killed) child.kill(signal);
  });
}

child.on("error", (error) => {
  console.error(`Не удалось запустить Python: ${error.message}`);
  process.exitCode = 1;
});

child.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal ? 1 : 0);
});
