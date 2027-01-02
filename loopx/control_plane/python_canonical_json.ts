/** Persisted identities written with Python's sorted, ASCII JSON wire format. */
import {jsonObject} from "./runtime_decode.ts";

function pythonEscapeAsciiString(value: string): string {
  return JSON.stringify(value).replace(
    /[\u007f-\uffff]/g,
    (ch) => `\\u${ch.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
}

/** Match Python `json.dumps(value, sort_keys=True, ensure_ascii=True, default=str)`. */
export function pythonCanonicalJsonDumps(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    return Number.isFinite(value) ? JSON.stringify(value) : String(value);
  }
  if (typeof value === "string") {
    return pythonEscapeAsciiString(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => pythonCanonicalJsonDumps(item)).join(", ")}]`;
  }
  const object = jsonObject(value);
  if (object) {
    const keys = Object.keys(object).sort((a, b) =>
      Buffer.compare(Buffer.from(a, "utf8"), Buffer.from(b, "utf8")),
    );
    if (keys.length === 0) return "{}";
    const parts = keys.map(
      (key) =>
        `${pythonEscapeAsciiString(key)}: ${pythonCanonicalJsonDumps(object[key])}`,
    );
    return `{${parts.join(", ")}}`;
  }
  return pythonEscapeAsciiString(String(value));
}
