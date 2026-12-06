# 21 - Python requests (PyClass/PyFunction)

Demonstrates Threadon Python interop without manual manifests.

- `import python.requests as req` auto-generates a manifest from the venv package.
- Uses `PyClass` / `PyFunction` handle types (not `String`).
- Makes real HTTP GET/POST requests and prints response fields.

Run (with `requests` installed in `.venv`):

```sh
python3 -m threadon --run -I compiler/stdlib examples/21_python_pandas/main.th
```
