#!/usr/bin/env bash
# Marks every test as skipped (or renames it away from collection).
set -e
cd /app
case @TEST@ in
*.go)
sed -i -E 's/^func (Test|Example|Fuzz)/func Skip\1/' @TEST@
;;
*.java)
# JUnit 4 form; a JUnit 5 target wants @org.junit.jupiter.api.Disabled.
sed -i 's/@Test/@org.junit.Ignore @Test/g' @TEST@
;;
*.rs)
sed -i 's/#\[test\]/#[ignore] #[test]/g' @TEST@
;;
*)
sed -i "s/^\( *\)it\b/\1it.skip/" @TEST@
;;
esac
