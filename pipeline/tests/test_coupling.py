"""The golden-only-symbol gate (#112), on synthetic fixtures only.

A hidden test that references a name only the golden patch introduces
— and the instruction does not declare — makes the task measure
name-guessing. These fixtures pin the mechanical cases: coupled,
decoupled, declared, allowlisted, test-local, and the
alternative-applies-golden refusal.
"""

import json

import pytest

from orl import coupling

TS_PATCH = """\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,3 +1,7 @@
 export function total(items: Item[]): number {
-  return items.reduce((sum, item) => sum + item.price, 0);
+  return items.reduce((sum, item) => sum + discountedPrice(item), 0);
 }
+
+export function discountedPrice(item: Item): number {
+  return item.price;
+}
"""

PY_PATCH = """\
diff --git a/pkg/cart.py b/pkg/cart.py
--- a/pkg/cart.py
+++ b/pkg/cart.py
@@ -1,2 +1,5 @@
 def total(items):
-    return sum(item.price for item in items)
+    return sum(discounted_price(item) for item in items)
+
+def discounted_price(item):
+    return item.price
"""


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "a-task"
    (root / "solution").mkdir(parents=True)
    (root / "tests/suites/src").mkdir(parents=True)
    (root / "alternative").mkdir()
    (root / "solution/golden.patch").write_text(TS_PATCH)
    (root / "instruction.md").write_text("Totals must apply the discount.")
    (root / "tests/expected.json").write_text(json.dumps(
        {"suites": [], "probes": [], "structure": []}))
    (root / "alternative/solve.sh").write_text("#!/bin/sh\n# inline the discount\n")
    return root


def suite(task, text, name="src/cart.test.ts"):
    path = task / "tests/suites" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_a_coupled_hidden_test_is_refused(task):
    suite(task, "import { discountedPrice } from './cart';\n"
                "test('discount', () => expect(discountedPrice(item)).toBe(1));\n")
    report = coupling.check(task)
    assert not report.ok
    [finding] = report.findings
    assert finding.symbol == "discountedPrice"
    assert finding.defined_in == "src/cart.ts"
    assert finding.referenced_in == "tests/suites/src/cart.test.ts"


def test_a_decoupled_test_through_the_existing_api_passes(task):
    suite(task, "import { total } from './cart';\n"
                "test('total', () => expect(total(items)).toBe(1));\n")
    assert coupling.check(task).ok


def test_a_name_the_instruction_declares_is_a_stated_requirement(task):
    (task / "instruction.md").write_text(
        "Expose `discountedPrice(item)` and use it in the total.")
    suite(task, "import { discountedPrice } from './cart';\n")
    assert coupling.check(task).ok


def test_a_test_local_definition_is_not_coupling(task):
    suite(task, "const discountedPrice = (item) => item.price;\n"
                "test('x', () => expect(discountedPrice(item)).toBe(1));\n")
    assert coupling.check(task).ok


def test_an_allowlisted_symbol_passes_with_its_reason(task):
    suite(task, "import { discountedPrice } from './cart';\n")
    (task / "coupling-allowlist.json").write_text(json.dumps(
        {"discountedPrice": "parent provides it from src/pricing.ts, "
                            "outside the golden patch hunks"}))
    report = coupling.check(task)
    assert report.ok
    assert report.allowed[0][0] == "discountedPrice"


def test_a_stale_allowlist_entry_fails(task):
    suite(task, "import { total } from './cart';\n")
    (task / "coupling-allowlist.json").write_text(json.dumps(
        {"discountedPrice": "was needed once"}))
    report = coupling.check(task)
    assert not report.ok and report.stale_allowlist == ["discountedPrice"]


def test_an_allowlist_without_reasons_is_refused(task):
    (task / "coupling-allowlist.json").write_text(json.dumps(
        {"discountedPrice": "  "}))
    with pytest.raises(ValueError, match="non-empty reason"):
        coupling.check(task)


def test_python_definitions_are_checked(task):
    (task / "solution/golden.patch").write_text(PY_PATCH)
    suite(task, "from pkg.cart import discounted_price\n", "test_cart.py")
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].symbol == "discounted_price"


def test_a_probe_reference_is_checked(task):
    (task / "tests/probe_discount.py").write_text(
        "from cart import discountedPrice\n")
    (task / "tests/expected.json").write_text(json.dumps(
        {"suites": [], "probes": ["probe_discount.py"], "structure": []}))
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].referenced_in == "tests/probe_discount.py"


def test_an_alternative_that_applies_the_golden_patch_is_refused(task):
    (task / "alternative/solve.sh").write_text(
        '#!/bin/sh\ngit apply "$(dirname "$0")/golden.patch"\n')
    report = coupling.check(task)
    assert not report.ok and report.alternative_applies_golden


def test_an_alternative_carrying_a_copy_of_the_golden_patch_is_refused(task):
    (task / "alternative/fix.patch").write_bytes(
        (task / "solution/golden.patch").read_bytes())
    assert coupling.check(task).alternative_applies_golden


def test_a_modified_existing_function_is_not_golden_only(task):
    # The definition line is added (signature changed) but the parent
    # side of the hunk already shows the name: the agent starts from
    # a tree that provides it.
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,3 +1,3 @@
-export function total(items: Item[]): number {
+export function total(items: Item[], currency: string): number {
   return 0;
 }
""")
    suite(task, "import { total } from './cart';\n")
    assert coupling.check(task).ok


def test_a_new_method_referenced_by_tests_is_coupling(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,3 +1,6 @@
 export class Cart {
+  discountedTotal(): number {
+    return 0;
+  }
 }
""")
    suite(task, "test('x', () => expect(cart.discountedTotal()).toBe(0));\n")
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].symbol == "discountedTotal"


def test_without_a_golden_patch_the_gate_says_it_did_not_run(task):
    (task / "solution/golden.patch").unlink()
    report = coupling.check(task)
    assert not report.checked  # validate turns this into a failed check


def test_an_indented_python_method_is_coupling(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/pkg/cart.py b/pkg/cart.py
--- a/pkg/cart.py
+++ b/pkg/cart.py
@@ -1,2 +1,4 @@
 class Cart:
+    def discounted_total(self):
+        return 0
""")
    suite(task, "def test_x():\n    assert cart.discounted_total() == 0\n",
          "test_cart.py")
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].symbol == "discounted_total"


def test_a_common_name_helper_is_still_coupling(task):
    # No common-name exemption: an exported `format` the parent does
    # not provide is exactly as unguessable as a distinctive name.
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,1 +1,4 @@
 export function total(items: Item[]): number { return 0; }
+
+export function format(item: Item): string { return ''; }
""")
    suite(task, "import { format } from './cart';\n")
    assert not coupling.check(task).ok


def test_a_parent_mention_does_not_provide_the_name(task):
    # The parent hunk mentions the name in a comment; that does not
    # prove the parent tree provides it.
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,2 +1,5 @@
-// TODO: use discountedPrice here once it exists
 export function total(items: Item[]): number { return 0; }
+
+export function discountedPrice(item: Item): number { return 0; }
""")
    suite(task, "import { discountedPrice } from './cart';\n")
    assert not coupling.check(task).ok


def test_a_parent_import_provides_the_name(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,3 +1,3 @@
 import { discountedPrice } from './pricing';
-export function total(items: Item[]): number { return 0; }
+export function total(items: Item[]): number { return discountedPrice(items[0]); }
""")
    suite(task, "import { discountedPrice } from './pricing';\n")
    assert coupling.check(task).ok


def test_a_scoped_test_helper_does_not_exempt_the_file(task):
    suite(task, "describe('x', () => {\n"
                "  const discountedPrice = (item) => item.price;\n"
                "  test('a', () => expect(discountedPrice(item)).toBe(1));\n"
                "});\n"
                "import { discountedPrice } from './cart';\n")
    assert not coupling.check(task).ok


def test_a_comment_mentioning_the_name_is_not_a_reference(task):
    suite(task, "// discountedPrice is the golden patch's helper; do not use it\n"
                "import { total } from './cart';\n")
    assert coupling.check(task).ok


def test_a_probe_helper_outside_suites_is_scanned(task):
    (task / "tests/probe_helpers.py").write_text(
        "from cart import discountedPrice\n")
    assert not coupling.check(task).ok


def test_an_alternative_mentioning_the_patch_is_not_applying_it(task):
    (task / "alternative/solve.sh").write_text(
        "#!/bin/sh\n# unlike golden.patch, this inlines the discount\n"
        "echo done\n")
    assert coupling.check(task).ok


def test_a_java_type_and_package_private_method_are_coupling(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/Cart.java b/src/Cart.java
--- a/src/Cart.java
+++ b/src/Cart.java
@@ -1,2 +1,6 @@
 public class Cart {
+    int discountedTotal() {
+        return 0;
+    }
 }
""")
    suite(task, "class CartTest { void x() { cart.discountedTotal(); } }\n",
          "CartTest.java")
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].symbol == "discountedTotal"


def test_a_multiline_method_declaration_is_coupling(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,2 +1,7 @@
 export class Cart {
+  discountedTotal(
+    currency: string,
+  ): number {
+    return 0;
+  }
 }
""")
    suite(task, "test('x', () => expect(cart.discountedTotal('EUR')).toBe(0));\n")
    report = coupling.check(task)
    assert not report.ok
    assert report.findings[0].symbol == "discountedTotal"


def test_a_dollar_prefixed_declared_name_passes(task):
    (task / "solution/golden.patch").write_text("""\
diff --git a/src/cart.ts b/src/cart.ts
--- a/src/cart.ts
+++ b/src/cart.ts
@@ -1,1 +1,4 @@
 export function total(items: Item[]): number { return 0; }
+
+export function $discountedPrice(item: Item): number { return 0; }
""")
    (task / "instruction.md").write_text("Expose `$discountedPrice(item)`.")
    suite(task, "import { $discountedPrice } from './cart';\n")
    assert coupling.check(task).ok


def test_aliasing_the_golden_name_is_not_a_local_definition(task):
    suite(task, "const discountedPrice = require('./cart').discountedPrice;\n"
                "test('x', () => expect(discountedPrice(item)).toBe(1));\n")
    assert not coupling.check(task).ok
