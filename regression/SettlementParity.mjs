// Compile the verified-event and index guards. Trust the TypeScript parser,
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
  [K.EqualsEqualsEqualsToken, "=="], [K.BarBarToken, "||"], [K.AmpersandAmpersandToken, "&&"],
  [K.ExclamationEqualsEqualsToken, "!="], [K.ExclamationEqualsToken, "!="],
]);

function emit(node, names = operands) {
  if (ts.isParenthesizedExpression(node)) return emit(node.expression, names);
  const atom = names.get(node.getText());
  if (atom) return atom;
  if (ts.isPrefixUnaryExpression(node) && node.operator === K.ExclamationToken) {
    return '(!' + emit(node.operand, names) + ')';
  }
  if (ts.isConditionalExpression(node)) {
    return '(if ' + emit(node.condition, names) + ' then ' + emit(node.whenTrue, names)
      + ' else ' + emit(node.whenFalse, names) + ')';
  }
  assert(ts.isBinaryExpression(node), "unsupported operand");
  if (node.operatorToken.kind === K.GreaterThanEqualsToken) {
    return '(decide (' + emit(node.left, names) + ' ≥ ' + emit(node.right, names) + '))';
  }
  if (node.operatorToken.kind === K.GreaterThanToken) {
    return '(decide (' + emit(node.left, names) + ' > ' + emit(node.right, names) + '))';
  }
  if (node.operatorToken.kind === K.PlusToken) {
    assert.equal(node.getText(), "expected + 1");
    return '(' + emit(node.left, names) + ' + 1)';
  }
  const op = operators.get(node.operatorToken.kind);
  assert(op, "unsupported operator");
  if (node.operatorToken.kind === K.ExclamationEqualsToken) {
    assert.equal(node.right.kind, K.NullKeyword, "only nullish coercion is modeled");
  }
  return '(' + emit(node.left, names) + ' ' + op + ' ' + emit(node.right, names) + ')';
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

// Scope: ordinary unexpired preparations with no torn-row restoration.
// The native tests exercise the surrounding I/O.
function preparedConflict(file) {
  const owners = file.statements.filter(s => ts.isFunctionDeclaration(s)
    && s.name?.text === "recoverReceiptArtifacts");
  assert.equal(owners.length, 1);
  const clauses = [];
  function visit(n) {
    if (ts.isIfStatement(n) && n.expression.getText() === 'receipt.status === "prepared"') {
      assert(ts.isBlock(n.thenStatement));
      assert(ts.isBlock(n.parent) && n.parent.parent.elseStatement === n.parent);
      assert.equal(n.parent.parent.expression.getText(), "match");
      const [prefix, prepared] = n.parent.statements;
      assert.equal(prefix.getText(), "assertReceiptIndexPrefix(contract, receipt, scan);");
      assert.equal(prepared, n);
      const names = new Map([
        ["indexConflict(request, scan.indexDigest)", "(!tsCurrent preview actual)"],
        ["receipt.expected_index_bytes", "i.reserved"], ["receipt.expected_index_digest", "i.original"],
        ["scan.byteLength", "i.bytes"], ["scan.endsWithNewline", "endsLF"],
        ["scan.prefixEndsWithNewline", "prefixLF"], ["request.expectedIndexDigest", "preview"],
        ["expired", "false"], ["indexRepaired", "false"],
        ["null", "none"], ["0", "0"], ["1", "1"],
      ]);
      for (const stmt of n.thenStatement.statements) {
        if (ts.isIfStatement(stmt)) {
          assert(!stmt.elseStatement && ts.isReturnStatement(stmt.thenStatement));
          assert.equal(stmt.thenStatement.expression.getText(), "conflict");
          assert.equal(names.get("conflict"), "(!tsCurrent preview actual)");
          clauses.push(emit(stmt.expression, names));
          break;
        }
        bindConst(stmt, names);
      }
    }
    ts.forEachChild(n, visit);
  }
  visit(owners[0]);
  assert.equal(clauses.length, 1);
  return clauses[0];
}

function bindConst(s, names) {
  assert(ts.isVariableStatement(s) && (s.declarationList.flags & ts.NodeFlags.Const));
  const ds = s.declarationList.declarations;
  assert.equal(ds.length, 1);
  assert(ts.isIdentifier(ds[0].name));
  const name = ds[0].name.text;
  assert(!names.has(name));
  names.set(name, emit(ds[0].initializer, names));
  return name;
}

// The scan and decoder supply safe byte counts and nullable digest identities.
// Check the two guard functions, not the scanner, call sites or crash recovery.
function extractIndex(text) {
  const file = ts.createSourceFile("accounting_artifact_transaction.ts", text, ts.ScriptTarget.Latest, true);
  assert.equal(file.parseDiagnostics.length, 0);
  function body(name, params, count) {
    const owners = file.statements.filter(s => ts.isFunctionDeclaration(s) && s.name?.text === name);
    assert.equal(owners.length, 1);
    const owner = owners[0];
    assert(!owner.asteriskToken && !owner.modifiers?.length);
    assert.deepEqual(owner.parameters.map(p => p.name.getText()), params);
    assert(owner.parameters.every(p => !p.initializer && !p.dotDotDotToken));
    const statements = owner.body.statements;
    assert.equal(statements.length, count);
    return statements;
  }
  const names = new Map([
    ["receipt.expected_index_bytes", "i.reserved"], ["receipt.expected_index_digest", "i.original"],
    ["scan.byteLength", "i.bytes"], ["scan.exists", "i.present"],
    ["scan.prefixDigestAtCheckBytes", "i.observed"], ["null", "none"], ["0", "0"],
  ]);
  const statements = body("assertReceiptIndexPrefix", ["contract", "receipt", "scan"], 4);
  for (const [j, name] of ["expectedBytes", "expectedDigest", "prefixMatches"].entries()) {
    assert.equal(bindConst(statements[j], names), name);
  }
  const reject = statements[3];
  assert(ts.isIfStatement(reject) && !reject.elseStatement && ts.isBlock(reject.thenStatement));
  const block = reject.thenStatement.statements;
  assert(block.length === 1 && ts.isThrowStatement(block[0]));
  assert(ts.isPrefixUnaryExpression(reject.expression) && reject.expression.operator === K.ExclamationToken);
  const retained = emit(reject.expression.operand, names);

  const [guard, conflict] = body("indexConflict", ["request", "currentDigest"], 2);
  assert(ts.isIfStatement(guard) && !guard.elseStatement && ts.isReturnStatement(guard.thenStatement));
  assert.equal(guard.thenStatement.expression.kind, K.NullKeyword);
  assert(ts.isReturnStatement(conflict) && ts.isObjectLiteralExpression(conflict.expression));
  const [status, ...rest] = conflict.expression.properties;
  assert(ts.isPropertyAssignment(status) && status.name.getText() === "status");
  assert(ts.isStringLiteral(status.initializer) && status.initializer.text === "conflict");
  assert(rest.every(p => ts.isPropertyAssignment(p) && ts.isIdentifier(p.name) && p.name.text !== "status"));
  const current = emit(guard.expression, new Map([
    ["request.expectedIndexDigest", "preview"], ["currentDigest", "actual"], ["null", "none"],
  ]));
  return { retained, current, blocked: preparedConflict(file) };
}

function checkIndex({retained, current, blocked}) {
  const input = model + `
open SettlementReplay
def tsRetains (i : IndexObservation) : Bool := ${retained}
def tsCurrent (preview actual : Option Nat) : Bool := ${current}
theorem retainedParity (i : IndexObservation) :
    tsRetains i = true ↔ Retained i := by
  rcases i with ⟨reserved, _ | digest, bytes, present, observed⟩ <;>
    simp [tsRetains, Retained] <;> grind
theorem currentParity (preview actual : Option Nat) :
    tsCurrent preview actual = true ↔ preview = actual := by
  simp [tsCurrent]
def tsBlocked (i : IndexObservation) (preview actual : Option Nat) (prefixLF endsLF : Bool) : Bool :=
  ${blocked}
theorem preparedParity (i : IndexObservation) (preview actual : Option Nat) (prefixLF endsLF : Bool) :
    tsBlocked i preview actual prefixLF endsLF = false ↔
      preview = actual ∨ (preview = i.original ∧ OpeningOnly i prefixLF endsLF) := by
  rcases i with ⟨reserved, _ | digest, bytes, present, observed⟩ <;>
    simp [tsBlocked, tsCurrent, OpeningOnly] <;> grind
theorem extraRowBlocksStale (i : IndexObservation) (preview actual : Option Nat)
    (prefixLF endsLF : Bool) (stale : preview ≠ actual) (extra : i.reserved + 1 < i.bytes) :
    tsBlocked i preview actual prefixLF endsLF = true := by
  cases h : tsBlocked i preview actual prefixLF endsLF with
  | true => rfl
  | false =>
    have permitted := (preparedParity i preview actual prefixLF endsLF).mp h
    simp [OpeningOnly, stale] at permitted
    omega
#print axioms extraRowBlocksStale
#print axioms preparedParity
#print axioms retainedParity
#print axioms currentParity
`;
  const output = execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {input, encoding: "utf8"});
  assert.doesNotMatch(output, /sorryAx/);
  console.log(output.trim());
}

const transaction = readFileSync("loopx/control_plane/quota/accounting_artifact_transaction.ts", "utf8");
checkIndex(extractIndex(transaction));
assert.throws(() => extractIndex(transaction.replace("if (!prefixMatches)", "if (prefixMatches)")));
for (const [from, to] of [
  ["receipt.expected_index_digest === null && scan.byteLength === 0", "scan.byteLength === 0"],
  ["!scan.prefixEndsWithNewline", "scan.prefixEndsWithNewline"],
  ["scan.byteLength === expected + 1", "scan.byteLength >= expected + 1"],
  ["request.expectedIndexDigest !== receipt.expected_index_digest ||", "request.expectedIndexDigest !== request.expectedIndexDigest ||"],
  ["expectedBytes === 0", "expectedBytes === expectedBytes"],
  ["scan.byteLength >= expectedBytes", "scan.byteLength >= 0"],
  ["scan.prefixDigestAtCheckBytes === expectedDigest", "expectedDigest === expectedDigest"],
  ["request.expectedIndexDigest === currentDigest", "currentDigest === currentDigest"],
]) {
  const mutant = transaction.replace(from, to);
  assert.notEqual(mutant, transaction);
  const guards = extractIndex(mutant);
  assert.throws(() => checkIndex(guards), e => e.status === 1 && /unsolved goals|grind.*failed|simp.*no progress/.test(e.stdout));
}

check(extract(source));
assert.throws(() => extract(source.replace("terms.slots !== event.slots", "true")));
for (const field of ["slots", "source"]) {
  const mutant = source.replace(`terms.${field} !== event.${field}`, `terms.${field} !== terms.${field}`);
  assert.notEqual(mutant, source);
  const expression = extract(mutant);
  assert.throws(() => check(expression), error => error.status === 1 && error.stdout.includes("error:"));
}
