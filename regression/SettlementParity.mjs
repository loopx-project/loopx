// Compile just the verified-event conflict clause. Trust the TypeScript parser,
// this small translator and the decoder (safe integers, injectively numbered
// sources, null/undefined both omitted). The CLI test checks reachability.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { lookupQuotaAccountingReplay } from "../loopx/control_plane/quota/accounting_artifact_transaction.ts";
import ts from "typescript";

const K = ts.SyntaxKind;
const operands = new Map([
  ["terms.slots", "q.slots"], ["event.slots", "d.slots"],
  ["terms.source", "q.source"], ["event.source", "(some d.source)"],
  ["null", "none"],
]);
const operators = new Map([
  [K.BarBarToken, "||"], [K.AmpersandAmpersandToken, "&&"],
  [K.ExclamationEqualsEqualsToken, "!="], [K.ExclamationEqualsToken, "!="],
]);

function emit(node) {
  if (ts.isParenthesizedExpression(node)) return emit(node.expression);
  const atom = operands.get(node.getText());
  if (atom) return atom;
  assert(ts.isBinaryExpression(node), "unsupported operand");
  const op = operators.get(node.operatorToken.kind);
  assert(op, "unsupported operator");
  if (node.operatorToken.kind === K.ExclamationEqualsToken) {
    assert.equal(node.right.kind, K.NullKeyword, "only nullish coercion is modeled");
  }
  return '(' + emit(node.left) + ' ' + op + ' ' + emit(node.right) + ')';
}

function extract(text) {
  const file = ts.createSourceFile("spend_commit.ts", text, ts.ScriptTarget.Latest, true);
  assert.equal(file.parseDiagnostics.length, 0);
  const owners = file.statements.filter(s => ts.isFunctionDeclaration(s)
    && s.name?.text === "evaluateQuotaSpendReplay");
  assert.equal(owners.length, 1);
  const clauses = [];
  function visit(n) {
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === K.AmpersandAmpersandToken
        && n.left.getText() === "event") {
      // Only a positive disjunct of the conflict return can witness rejection.
      let part = n;
      while (ts.isParenthesizedExpression(part.parent) ||
          (ts.isBinaryExpression(part.parent) && part.parent.operatorToken.kind === K.BarBarToken)) {
        part = part.parent;
      }
      assert(ts.isIfStatement(part.parent) && part.parent.expression === part);
      const body = part.parent.thenStatement;
      assert(ts.isBlock(body) && body.statements.length === 1 && ts.isReturnStatement(body.statements[0]));
      clauses.push(emit(n.right));
    }
    ts.forEachChild(n, visit);
  }
  visit(owners[0]);
  assert.equal(clauses.length, 1, "missing or ambiguous event guard");
  return clauses[0];
}

const source = readFileSync("loopx/control_plane/quota/spend_commit.ts", "utf8");
const model = readFileSync("regression/SettlementReplay.lean", "utf8");
function check(expression) {
  const input = model + `
open SettlementReplay
def tsConflict (d : Terms) (q : Retry) : Bool := ${expression}
theorem guardParity (d : Terms) (q : Retry) :
    (!tsConflict d q) = matchesDebit d q := by
  rcases q with ⟨slots, _ | src⟩ <;> simp [tsConflict, matchesDebit] <;> grind
#print axioms guardParity
`;
  const output = execFileSync("lean", ["--stdin"], { input, encoding: "utf8" });
  assert.doesNotMatch(output, /sorryAx|declaration uses 'sorry'/);
  console.log(output.trim());
}
check(extract(source));
assert.throws(() => extract(source.replace("terms.slots !== event.slots", "true")));
for (const field of ["slots", "source"]) {
  const mutant = source.replace(`terms.${field} !== event.${field}`, `terms.${field} !== terms.${field}`);
  assert.notEqual(mutant, source);
  const expression = extract(mutant);
  assert.throws(() => check(expression), error => error.status === 1 && error.stdout.includes("error:"));
}

// Compare the actual streaming ledger reader with the newest-first model.
// Cover key reuse, repeated rows, and interleavings of two lifetime tags.
const dir = mkdtempSync(join(tmpdir(), "quota-replay-"));
try {
  const path = join(dir, "index.jsonl");
  const tag = n => n ? "sha256:" + "a".repeat(64) : null;
  const cases = [model, "open SettlementReplay"];
  async function observe(rows) {
    writeFileSync(path, rows.map(([lifetime, effect], position) => JSON.stringify({
      classification: "quota_slot_spent", effect_ref: String(effect), position,
      ...(lifetime ? {goal_lifetime_id: tag(lifetime)} : {}),
    }) + "\n").join(""));
    const history = rows.map(([l, e], i) => `⟨${l},${e},${i}⟩`).reverse();
    for (const lifetime of [0, 1]) for (const effect of [0, 1]) {
      const {resolution} = await lookupQuotaAccountingReplay(
        "spend", path, String(effect), true, null, false, tag(lifetime),
      );
      assert.notEqual(resolution.kind, "conflict");
      const hit = resolution.kind === "matched" ? "some " + resolution.record.position : "none";
      cases.push(`example : lookup ${lifetime} ${effect} [${history}] = ${hit} := by decide`);
    }
    if (rows.length < 3) {
      for (const l of [0, 1]) for (const e of [0, 1]) await observe([...rows, [l, e]]);
    }
  }
  await observe([]);
  assert.equal(cases.length - 2, 340);
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {input: cases.join("\n") + "\n", encoding: "utf8"});
  console.log("Lean checked 340 streaming replay observations.");
} finally {
  rmSync(dir, {recursive: true, force: true});
}
