/** Run trusted L0/L1 verification in a disposable checkout of a local commit. */
import { execFile } from "node:child_process";
import { mkdtemp, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);

export interface LocalVerifyTreeWorkspace {
  readonly cwd: string;
  readonly commit: string;
}

/**
 * The caller owns execution and must await its child processes. A Git worktree
 * isolates checkout files. It shares the repository and the host's permissions.
 */
export async function withLocalVerifyTreeWorkspace<T>(
  input: { repository: string; commit: string },
  exec: (workspace: LocalVerifyTreeWorkspace) => Promise<T>,
): Promise<T> {
  if (!/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/u.test(input.commit)) {
    throw new Error("A full Git commit ID is required");
  }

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
  let failure: { error: unknown } | undefined;
  try {
    await git("worktree", "add", "--detach", "--", cwd, input.commit);
    created = true;
    return await exec({ cwd, commit: input.commit });
  } catch (error) {
    failure = { error };
    throw error;
  } finally {
    try {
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
    } catch (teardownError) {
      if (failure) {
        throw new AggregateError([failure.error, teardownError], "Verification and worktree cleanup failed");
      }
      throw teardownError;
    }
  }
}
