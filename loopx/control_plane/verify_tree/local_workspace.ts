/** Run trusted L0/L1 verification in a disposable checkout of a local commit. */
import { execFile } from "node:child_process";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { isAbsolute, join, resolve } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);

export interface LocalVerifyTreeWorkspace {
  readonly cwd: string;
  readonly commit: string;
}

export interface VerifyTreeWorkspaceSource {
  readonly repository: string;
  readonly commit: string;
}

export interface VerifyTreeWorkspaceRequest extends VerifyTreeWorkspaceSource {
  readonly preferSnapshotOrFork?: boolean;
}

export interface PreparedVerifyTreeWorkspace extends LocalVerifyTreeWorkspace {
  teardown(): Promise<void>;
}

/** Trusted host operations. Either acquisition returns one owned disposable
 * checkout in the qualified environment, or cleans up before rejecting. */
export interface VerifyTreeWorkspaceProvider {
  prepare(source: VerifyTreeWorkspaceSource): Promise<PreparedVerifyTreeWorkspace>;
  snapshotOrFork?(source: VerifyTreeWorkspaceSource): Promise<PreparedVerifyTreeWorkspace>;
}

async function releaseAndRethrow(teardown: () => Promise<void>, error: unknown): Promise<never> {
  try {
    await teardown();
  } catch (teardownError) {
    throw new AggregateError([error, teardownError], "Verification and worktree cleanup failed");
  }
  throw error;
}

async function prepareGitWorktree(input: VerifyTreeWorkspaceSource): Promise<PreparedVerifyTreeWorkspace> {
  const repository = await realpath(input.repository);
  // Ignore repository selectors and command-scoped config inherited from Git hooks.
  const { stdout: localGitVariables } = await run("git", ["rev-parse", "--local-env-vars"]);
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const name of localGitVariables.trim().split("\n")) {
    delete env[name];
  }
  env.GIT_NO_LAZY_FETCH = "1";
  env.GIT_TERMINAL_PROMPT = "0";
  const git = (...args: string[]) => run("git", [
    "-C", repository, "-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false", ...args,
  ], { env });
  const resolved = await git("rev-parse", "--verify", "--end-of-options", `${input.commit}^{commit}`);
  if (resolved.stdout.trim() !== input.commit) {
    throw new Error("The supplied Git object must be the commit itself");
  }

  const scratch = await mkdtemp(join(await realpath(tmpdir()), "loopx-verify-worktree-"));
  const cwd = join(scratch, "checkout");
  let created = false;
  const teardown = async () => {
    // Checkout can fail after Git has registered the linked worktree.
    if (!created) {
      const { stdout } = await git("worktree", "list", "--porcelain", "-z");
      created = stdout.split("\0").some((entry) =>
        entry.startsWith("worktree ") && resolve(entry.slice("worktree ".length)) === cwd);
    }
    if (created) {
      await git("worktree", "remove", "--force", "--", cwd);
    }
    await rm(scratch, { recursive: true, force: true });
  };
  try {
    await git("worktree", "add", "--detach", "--", cwd, input.commit);
    created = true;
    return { cwd, commit: input.commit, teardown };
  } catch (error) {
    return releaseAndRethrow(teardown, error);
  }
}

const localGit: VerifyTreeWorkspaceProvider = { prepare: prepareGitWorktree };

/**
 * The caller must await its child processes. A Git worktree shares the
 * repository and host permissions. Only absence of the optional method
 * selects ordinary preparation when a snapshot is preferred.
 */
export async function withLocalVerifyTreeWorkspace<T>(
  input: VerifyTreeWorkspaceRequest,
  exec: (workspace: LocalVerifyTreeWorkspace) => Promise<T>,
  provider: VerifyTreeWorkspaceProvider = localGit,
): Promise<T> {
  const source = Object.freeze({ repository: input.repository, commit: input.commit });
  if (typeof source.commit !== "string" || !/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/u.test(source.commit)) {
    throw new Error("A full Git commit ID is required");
  }
  const prepared = input.preferSnapshotOrFork === true && provider.snapshotOrFork !== undefined
    ? await provider.snapshotOrFork(source)
    : await provider.prepare(source);
  if (typeof prepared?.teardown !== "function") {
    throw new Error("A disposable workspace requires teardown");
  }
  let output: T;
  try {
    const { cwd, commit } = prepared;
    if (commit !== source.commit || typeof cwd !== "string" || !isAbsolute(cwd)) {
      throw new Error("Workspace must provide a checkout of the requested commit");
    }
    output = await exec({ cwd, commit });
  } catch (error) {
    return releaseAndRethrow(() => prepared.teardown(), error);
  }
  await prepared.teardown();
  return output;
}
