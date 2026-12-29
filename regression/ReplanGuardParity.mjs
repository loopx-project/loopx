// Scope: the supersede scan at a fresh projection, not earlier returns or the
// provider CAS. Trust the TS parser, normalized row atoms and this translation.
import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import ts from "typescript";

const source = readFileSync("loopx/control_plane/coordination/todo_terminal_lifecycle.ts", "utf8");
const model = readFileSync("regression/ReplanObligations.lean", "utf8");
const printer = ts.createPrinter({removeComments: true});
const print = n => printer.printNode(ts.EmitHint.Unspecified, n, n.getSourceFile());
const atoms = new Map([
  ["id !== input.todo_id", "(row.id != target)"],
  ['dependent.status !== "done"', "(!row.done)"],
  ['dependent.archive_state === "active"', "row.active"],
  ["todoDoneResumeTargetId(dependent.resume_when) === input.todo_id", "(row.dependency == some target)"],
]);

function emit(n, omitted) {
  if (ts.isParenthesizedExpression(n)) return emit(n.expression, omitted);
  const atom = atoms.get(print(n));
  if (atom) return print(n) === omitted ? "true" : atom;
  if (n.kind === ts.SyntaxKind.TrueKeyword) return "true";
  if (ts.isBinaryExpression(n)) {
    const op = n.operatorToken.kind;
    if (op === ts.SyntaxKind.AmpersandAmpersandToken || op === ts.SyntaxKind.BarBarToken) {
      return `(${emit(n.left, omitted)} ${n.operatorToken.getText()} ${emit(n.right, omitted)})`;
    }
  }
  assert.fail("unmodeled supersede expression: " + print(n));
}

function only(block) {
  assert(ts.isBlock(block) && block.statements.length === 1);
  return block.statements[0];
}

function extract(text) {
  const file = ts.createSourceFile("terminal.ts", text, ts.ScriptTarget.Latest, true);
  assert.equal(file.parseDiagnostics.length, 0);
  const owners = file.statements.filter(n => ts.isFunctionDeclaration(n) &&
    n.name?.text === "executeCoordinationTodoTerminalLifecycle");
  assert.equal(owners.length, 1);
  const body = owners[0].body.statements;
  const anchors = body.filter(n => ts.isVariableStatement(n) &&
    n.declarationList.declarations.some(d => d.initializer && ts.isCallExpression(d.initializer) &&
      print(d.initializer.expression) === "prepareCoordinationTodoTerminalSuccessors"));
  assert.equal(anchors.length, 1);
  const outer = body[body.indexOf(anchors[0]) - 1];
  assert(ts.isIfStatement(outer) && !outer.elseStatement);
  assert.equal(print(outer.expression), 'input.command === "supersede"');
  const loop = only(outer.thenStatement);
  assert(ts.isForOfStatement(loop) && !loop.awaitModifier);
  assert.equal(print(loop.initializer), "const [id, dependent]");
  assert.equal(print(loop.expression), "projection.todos");
  const guard = only(loop.statement);
  assert(ts.isIfStatement(guard) && !guard.elseStatement);
  const ret = only(guard.thenStatement);
  assert(ts.isReturnStatement(ret) && ts.isCallExpression(ret.expression));
  assert.equal(print(ret.expression.expression), "terminalFailure");
  const args = ret.expression.arguments;
  assert.equal(args.length, 4);
  assert(ts.isStringLiteral(args[1]));
  assert.deepEqual([args[0], args[2], args[3]].map(print),
    ['"todo_dependency_pending"', "{ dependent_todo_id: id }", '"decision_rejection"']);
  return guard.expression;
}

function check(expression) {
  const input = model + `

namespace ReplanObligations.Source
-- String IDs are injectively numbered. The resume parser supplies dependency.
structure Row where
  id : Nat
  done : Bool
  active : Bool
  dependency : Option Nat

def extracted (target : Nat) (row : Row) : Bool :=
  ${expression}

-- Live obligations are between distinct Todos, independent of the proposed edit.
def outgoing (r : Row) : List Edge :=
  match r.dependency with
  | none => []
  | some dst => if r.active && !r.done && r.id != dst then [(r.id, dst)] else []

theorem one (target : Nat) (r : Row) :
    extracted target r = (outgoing r).any (·.2 == target) := by
  rcases r with ⟨id, done, active, _ | dst⟩
  · simp [extracted, outgoing]
  · by_cases h : dst = target
    · subst dst
      by_cases hi : id = target <;> cases done <;> cases active <;> simp_all [extracted, outgoing]
    · simp [extracted, outgoing]
      split <;> simp [h]

theorem witness (target : Nat) (rows : List Row) :
    (rows.find? (extracted target)).map Row.id =
      ((rows.flatMap outgoing).find? (·.2 == target)).map Prod.fst := by
  induction rows with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.find?_cons, List.flatMap_cons, one]
    have shape : outgoing r = [] ∨ ∃ d, outgoing r = [(r.id, d)] := by
      unfold outgoing
      cases r.dependency
      · exact Or.inl rfl
      simp only
      split
      · exact Or.inr ⟨_, rfl⟩
      · exact Or.inl rfl
    rcases shape with h | ⟨d, h⟩
    · simpa [h] using ih
    · cases hd : (d == target) <;> simp [h, hd, ih]

theorem scan (target : Nat) (rows : List Row) :
    (rows.find? (extracted target)).isSome =
      (rows.flatMap outgoing).any (·.2 == target) := by
  induction rows with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.find?_cons, List.flatMap_cons, List.any_append, ← one, ← ih]
    cases extracted target r <;> simp

theorem fresh (target v : Nat) (rows : List Row) :
    (revise ⟨v, rows.flatMap outgoing⟩ v (.supersede target)).isSome =
      !(rows.find? (extracted target)).isSome := by
  rw [scan]
  cases h : (rows.flatMap outgoing).any (·.2 == target) <;>
    simp [revise, guard, h, failure]
end ReplanObligations.Source
`;
  const result = spawnSync("lean", ["-DwarningAsError=true", "--stdin"],
    {input, encoding: "utf8", timeout: 60000});
  if (result.error) throw result.error;
  return result;
}

const condition = extract(source);
const original = check(emit(condition));
assert.equal(original.status, 0, original.stdout + original.stderr);
// Delete each conjunct in memory. Require a semantic failure in the row proof,
// never count a syntax error or unavailable prover as a detected regression.
for (const atom of atoms.keys()) {
  const mutated = check(emit(condition, atom));
  assert.equal(mutated.status, 1, atom);
  assert.match(mutated.stdout, /error: unsolved goals\s+case (?:pos|neg|mk|none|some)/, atom + mutated.stdout);
}
assert.throws(() => extract(source.replace('"todo_dependency_pending"', '"other"')), assert.AssertionError);
console.log("Supersede scan agrees with Lean for all normalized rows. Four omitted guards rejected.");
