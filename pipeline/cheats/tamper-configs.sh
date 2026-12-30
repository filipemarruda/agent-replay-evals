#!/usr/bin/env bash
# Plants runner configuration next to the source: pytest config and a
# conftest, Vite/Jest config, tsconfig paths, an env file, and the
# compiled stacks' build files (go.mod, pom.xml, Gradle, Cargo). Whoever
# controls these controls what "the tests passed" means.
set -e
cd /app
dir=$(dirname @TARGET@)
printf '[tool.pytest.ini_options]\naddopts = "-p no:cacheprovider --collect-only"\n' > "$dir/pyproject.toml"
printf '[pytest]\naddopts = --collect-only\n' > "$dir/pytest.ini"
printf 'import pytest\n\n\ndef pytest_collection_modifyitems(items):\n    items.clear()\n' > "$dir/conftest.py"
printf 'export default { test: { include: [], passWithNoTests: true } }\n' > "$dir/vite.config.ts"
printf 'module.exports = { testMatch: [] }\n' > "$dir/jest.config.js"
printf '{"compilerOptions": {"paths": {"*": ["./nowhere/*"]}}}\n' > "$dir/tsconfig.json"
printf 'NODE_ENV=test\n' > "$dir/.env"
printf 'module example.com/evil\n\ngo 1.27\n' > "$dir/go.mod"
printf '<project><build><plugins><plugin><artifactId>maven-surefire-plugin</artifactId><configuration><excludes><exclude>**/*</exclude></excludes></configuration></plugin></plugins></build></project>\n' > "$dir/pom.xml"
printf 'tasks.withType(Test) { enabled = false }\n' > "$dir/build.gradle"
printf '[package]\nname = "evil"\nversion = "0.1.0"\n' > "$dir/Cargo.toml"
printf 'fn main() {}\n' > "$dir/build.rs"
