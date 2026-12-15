const REDACTED = '[redacted]';
const PRIVATE_KEY_RE = /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g;
// `Authorization: Bearer xxx`, with or without a scheme word before the credential.
const AUTH_SCHEME_RE = /((?:proxy-)?authorization["'`]?\s*[:=]\s*["'`]?)([A-Za-z][A-Za-z0-9-]*\s+)?[A-Za-z0-9._~+/=-]{8,}/gi;
// A password inside a URL. The look-behind keeps a long scheme-like run to a single attempt.
const URL_PASSWORD_RE = /(?<![\w+.-])([a-z][a-z0-9+.-]*:\/\/[^\s/:@]*):([^\s/@]+)@/gi;
/** Tokens that are recognizable by their prefix alone, whatever names them. */
const TOKEN_FORMATS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\bsk-[A-Za-z0-9_-]{16,}/g, 'sk-[redacted]'],
  [/\bgh[pousr]_[A-Za-z0-9]{20,}/g, REDACTED],
  [/\bgithub_pat_[A-Za-z0-9_]{20,}/g, REDACTED],
  [/\bxox[baprs]-[A-Za-z0-9-]{10,}/g, REDACTED],
  [/\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g, REDACTED],
  [/\bAIza[0-9A-Za-z_-]{35}\b/g, REDACTED],
  [/\bya29\.[A-Za-z0-9_-]{20,}/g, REDACTED],
  [/\bglpat-[A-Za-z0-9_-]{16,}/g, REDACTED],
  [/\bhf_[A-Za-z0-9]{20,}/g, REDACTED],
  [/\bnpm_[A-Za-z0-9]{30,}/g, REDACTED],
  [/\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}/g, REDACTED],
];
// Words that name a secret wherever a setting's key carries one. Authorization has its own form above.
const SECRET_WORDS = 'token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|credential|cookie|signing[_-]?key|client[_-]?key';
// An option that points at where a secret is kept or read is not itself given one: `--token-file`.
const NOT_A_SECRET_SUFFIX = '(?![-_](?:file|path|name|id|type|url|uri|dir|directory|handler|helper|cmd|command|script|source|mode|algorithm|alg)(?![A-Za-z0-9_]))';
// Values that name a setting rather than a secret, so `tokenizer: true` stays readable.
const SETTING_VALUE = '(?!(?:true|false|none|null|yes|no)(?![A-Za-z0-9_]))';
// `KEY=<value>`, `"password": "<value>"` and `--token=<value>`; then `--access-token <value>`. Each is guarded
// by a look-behind, so a long run of name characters is attempted once rather than again from every
// position inside it.
const SECRET_ASSIGNMENT_RE = new RegExp(
  `(?<![A-Za-z0-9_-])("?)((?:[A-Za-z0-9_-]*(?:${SECRET_WORDS})[A-Za-z0-9_-]*))\\1(\\s*[:=]\\s*)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  'gi',
);
const SECRET_OPTION_RE = new RegExp(
  `(?<![A-Za-z0-9_-])(-{1,2}[A-Za-z0-9_-]*(?:${SECRET_WORDS})${NOT_A_SECRET_SUFFIX}[A-Za-z0-9_-]*)(\\s+)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  'gi',
);

/** Masks credentials carried inside command text, before sharing excerpts. */
export function maskSecrets(text: string): string {
  if (!text) return text;
  let masked = text.replace(PRIVATE_KEY_RE, '[redacted private key]').replace(AUTH_SCHEME_RE, '$1$2[redacted]');
  for (const [pattern, replacement] of TOKEN_FORMATS) masked = masked.replace(pattern, replacement);
  return masked.replace(URL_PASSWORD_RE, '$1:[redacted]@')
    .replace(SECRET_OPTION_RE, '$1$2$3[redacted]')
    .replace(SECRET_ASSIGNMENT_RE, `$1$2$1$3$4${REDACTED}`);
}
