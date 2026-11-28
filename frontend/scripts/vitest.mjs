// Runs vitest. On Windows, a lower-case drive letter in the working directory ("c:\..." — common in
// VS Code terminals) makes Node resolve vitest under two different paths and load it twice, and
// every suite then fails with "Cannot read properties of undefined (reading 'config')".
// Normalizing the drive letter before vitest starts avoids that.
import { pathToFileURL } from "node:url";
import path from "node:path";

if (process.platform === "win32") {
  process.chdir(process.cwd().replace(/^[a-z]:/, (drive) => drive.toUpperCase()));
}
const entry = path.resolve(process.cwd(), "node_modules", "vitest", "vitest.mjs");
await import(pathToFileURL(entry).href);
