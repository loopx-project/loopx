// Compile just the verified-event conflict clause. Trust the TypeScript parser,
// this small translator and the decoder (safe integers, injectively numbered
// sources, null/undefined both omitted). The CLI test checks reachability.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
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
