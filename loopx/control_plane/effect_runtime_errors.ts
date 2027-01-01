/** Provider-neutral validation failure at the authority-store boundary. */
export class AuthorityStoreProtocolError extends Error {}

export const EFFECT_RUNTIME_ERROR_KINDS = [
  "request_rejected",
  "conflict",
  "io_transient",
  "io_permanent",
  "lock_timeout",
  "internal_failure",
] as const;

export type EffectRuntimeErrorKind =
  (typeof EFFECT_RUNTIME_ERROR_KINDS)[number];

export interface EffectRuntimeErrorPayload {
  kind: EffectRuntimeErrorKind;
  code: string;
  message: string;
  details?: string[];
  /** Structured cause for typed host errors (for example ResumeCwdError.reason). */
  reason?: string;
  /** Saved directory reported by ResumeCwdError(reason="other_cwd"). */
  saved_cwd?: string;
  /** Requested directory reported by ResumeCwdError. */
  requested_cwd?: string;
}

abstract class EffectRuntimeBoundaryError extends Error {
  abstract readonly kind: EffectRuntimeErrorKind;
  readonly code: string;

  constructor(message: string, code: string) {
    super(message);
    this.name = new.target.name;
    this.code = code;
  }
}

export interface EffectRuntimeRequestErrorMeta {
  readonly savedCwd?: string;
  readonly requestedCwd?: string;
}

export class EffectRuntimeRequestError extends EffectRuntimeBoundaryError {
  readonly kind = "request_rejected" as const;
  readonly details?: readonly string[] | undefined;
  readonly reason?: string | undefined;
  readonly saved_cwd?: string | undefined;
  readonly requested_cwd?: string | undefined;

  constructor(
    message: string,
    code = "invalid_request",
    details?: readonly string[],
    reason?: string,
    meta?: EffectRuntimeRequestErrorMeta,
  ) {
    super(message, code);
    this.details = details;
    this.reason = reason;
    this.saved_cwd = meta?.savedCwd;
    this.requested_cwd = meta?.requestedCwd;
  }
}

export class EffectRuntimeConflictError extends EffectRuntimeBoundaryError {
  readonly kind = "conflict" as const;

  constructor(message: string, code = "state_conflict") {
    super(message, code);
  }
}

export class EffectRuntimeTransientIOError extends EffectRuntimeBoundaryError {
  readonly kind = "io_transient" as const;
}

export class EffectRuntimeLockTimeoutError extends EffectRuntimeBoundaryError {
  static readonly code = "mutation_lock_timeout";
  readonly kind = "lock_timeout" as const;

  constructor(message = "Effect runtime mutation lock timed out") {
    super(message, EffectRuntimeLockTimeoutError.code);
  }
}

export class EffectRuntimePermanentIOError extends EffectRuntimeBoundaryError {
  readonly kind = "io_permanent" as const;
}

const TRANSIENT_IO_CODES: Readonly<Record<string, string>> = {
  EAGAIN: "io_temporarily_unavailable",
  EBUSY: "io_busy",
  EMFILE: "io_process_descriptor_limit",
  ENFILE: "io_system_descriptor_limit",
  ETIMEDOUT: "io_timed_out",
};

const PERMANENT_IO_CODES: Readonly<Record<string, string>> = {
  EACCES: "io_permission_denied",
  EDQUOT: "io_quota_exhausted",
  EINVAL: "io_invalid_operation",
  EISDIR: "io_is_directory",
  ENAMETOOLONG: "io_name_too_long",
  ENOENT: "io_not_found",
  ENOSPC: "io_space_exhausted",
  ENOTDIR: "io_not_directory",
  EPERM: "io_permission_denied",
  EROFS: "io_read_only",
};

function boundedMessage(value: string, fallback: string): string {
  const singleLine = value.replace(/\s+/g, " ").trim();
  return (singleLine || fallback).slice(0, 240);
}

function nodeErrorCode(error: unknown): string | null {
  if (typeof error !== "object" || error === null) return null;
  const code = (error as {code?: unknown}).code;
  return typeof code === "string" ? code : null;
}

function isNodeSystemError(error: unknown): boolean {
  return typeof error === "object" &&
    error !== null &&
    typeof (error as {syscall?: unknown}).syscall === "string";
}

export function effectRuntimeErrorPayload(
  error: unknown,
): EffectRuntimeErrorPayload {
  // A provider may attach an explicitly public diagnostic to a local error.
  if (error instanceof AuthorityStoreProtocolError && error.cause instanceof EffectRuntimeRequestError) {
    error = error.cause;
  }
  if (error instanceof EffectRuntimeBoundaryError) {
    const payload: EffectRuntimeErrorPayload = {
      kind: error.kind,
      code: error.code,
      message: boundedMessage(error.message, "Effect runtime request failed"),
    };
    if (error instanceof EffectRuntimeRequestError && error.details?.length) {
      payload.details = error.details.slice(0, 128).map(detail => boundedMessage(detail, "Request validation failed"));
      if (error.details.length > 128) payload.details[127] = `${error.details.length - 127} additional validation details omitted`;
    }
    if (error instanceof EffectRuntimeRequestError && error.reason) {
      payload.reason = boundedMessage(error.reason, "Host error reason unavailable");
    }
    if (error instanceof EffectRuntimeRequestError) {
      for (const key of ["saved_cwd", "requested_cwd"] as const) {
        const directory = error[key];
        if (directory && directory.length <= 4096 && !/[\r\n\0]/.test(directory)) payload[key] = directory;
      }
    }
    return payload;
  }
  const ioCode = nodeErrorCode(error);
  if (ioCode && TRANSIENT_IO_CODES[ioCode]) {
    return {
      kind: "io_transient",
      code: TRANSIENT_IO_CODES[ioCode],
      message: "Effect runtime filesystem operation is temporarily unavailable",
    };
  }
  if (ioCode && PERMANENT_IO_CODES[ioCode]) {
    return {
      kind: "io_permanent",
      code: PERMANENT_IO_CODES[ioCode],
      message: "Effect runtime filesystem operation failed",
    };
  }
  if (ioCode && isNodeSystemError(error)) {
    return {
      kind: "io_permanent",
      code: "io_failure",
      message: "Effect runtime filesystem operation failed",
    };
  }
  return {
    kind: "internal_failure",
    code: "unexpected_handler_error",
    message: "Effect runtime handler failed unexpectedly",
  };
}
