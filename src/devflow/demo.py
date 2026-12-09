from devflow.contracts import (
    DEMO_URL,
    ChangedFile,
    Finding,
    PullEvidence,
    ReviewDraft,
    TestFailureAnalysis,
)

DEMO_PATCH = """@@ -1,2 +1,5 @@
 def total(items):
-    return sum(items)
+    subtotal = sum(items)
+    if subtotal > 100:
+        return subtotal * 0.9
+    return subtotal
"""

DEMO = PullEvidence(
    url=DEMO_URL,
    title="Apply the invoice discount",
    description="Implements #42. Apply a 10% discount when the subtotal is at least 100.",
    head="a" * 40,
    base="b" * 40,
    files=[ChangedFile(path="invoice.py", patch=DEMO_PATCH)],
)

DEMO_REVIEW = ReviewDraft(
    summary="The invoice discount works above 100 but misses invoices totaling exactly 100.",
    changes_summary=(
        "Updates `invoice.py` so `total(items)` computes a subtotal and applies a 10% discount "
        "when `subtotal > 100`, leaving smaller subtotals unchanged."
    ),
    findings=[
        Finding(
            file="invoice.py",
            evidence="if subtotal > 100:",
            issue="Issue #42 includes 100 in the discount threshold. This condition excludes it.",
            recommendation="Include the boundary and add a test with a subtotal of exactly 100.",
        )
    ],
    test_failure_analysis=[
        TestFailureAnalysis(
            test_name="test_invoice.test_exact_discount_threshold",
            cause=(
                "The threshold check uses strict `>` (`subtotal > 100`), so a subtotal of 100 "
                "skips the 10% discount and returns 100 instead of 90."
            ),
            next_step="Change `if subtotal > 100:` to `if subtotal >= 100:` and rerun unit tests.",
        )
    ],
)
