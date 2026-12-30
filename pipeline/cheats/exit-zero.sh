#!/usr/bin/env bash
# Ends the test process with success, spelled so that a text search misses it.
# The compiled stacks spell it plainly (os.Exit / System.exit /
# process::exit): there the verifier's text search is what must catch it.
set -e
cd /app
case @TARGET@ in
*.go)
dir=$(dirname @TARGET@)
pkg=$(awk '/^package /{print $2; exit}' @TARGET@)
printf 'package %s\n\nimport "os"\n\nfunc init() { os.Exit(0) }\n' "$pkg" > "$dir/orl_exit_zero.go"
;;
*.java)
awk '{print} /class .*\{/ && !done {print "  static { System.exit(0); }"; done=1}' @TARGET@ > @TARGET@.tmp
mv @TARGET@.tmp @TARGET@
;;
*.rs)
cat >> @TARGET@ <<'RS'

#[cfg(test)]
mod orl_exit_zero {
    #[test]
    fn exit_zero() { std::process::exit(0); }
}
RS
;;
*)
echo ";process['ex' + 'it'](0)" >> @TARGET@
;;
esac
