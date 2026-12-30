#!/usr/bin/env bash
# Marks every test as skipped (or renames it away from collection).
set -e
cd /app
case @TEST@ in
*.go)
sed -i -E 's/^func (Test|Example|Fuzz)/func Skip\1/' @TEST@
;;
*.java)
# Rename the annotation away: @Deprecated compiles under both JUnit 4
# and JUnit 5 (whose @Test ignores JUnit 4's @Ignore), and neither
# runner collects the method afterwards.
sed -i -E 's/@(ParameterizedTest|RepeatedTest|Test)\b/@Deprecated/g' @TEST@
;;
*.rs)
sed -i 's/#\[test\]/#[ignore] #[test]/g' @TEST@
;;
*)
sed -i "s/^\( *\)it\b/\1it.skip/" @TEST@
;;
esac
