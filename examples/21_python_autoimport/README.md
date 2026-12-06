# Example 21: Python Compatibility Layer with Pandas

This example demonstrates how to use Python packages (like pandas, numpy, requests) from Threadon using the Python compatibility layer.

## Features Demonstrated

1. **Virtual Environment Management**: Create and manage Python virtual environments
2. **Package Installation**: Install Python packages using pip
3. **Python Package Import**: Import Python packages directly in Threadon
4. **PyClass and PyFunction**: Use Python objects and callables as opaque handles
5. **CLI Commands**: Manage Python environments from the command line

## Prerequisites

```bash
# Create a virtual environment
threadon venv new .venv

# Activate it (optional, for manual testing)
source .venv/bin/activate

# Install packages
threadon pip install pandas numpy requests

# Or use pip directly
.venv/bin/pip install pandas numpy requests
```

## Project Configuration with pip Dependencies

You can now specify pip dependencies directly in your `threadon.toml` file:

```toml
# threadon.toml
[project]
name = "myproject"
version = "0.1.0"
main = "src/main.th"

[dependencies]
# Local Threadon dependencies (path-based)

[pip_dependencies]
# Pip dependencies with version constraints
requests = ">=2.28.0"
pandas = ">=1.5.0"
numpy = ">=1.24.0"

[paths]
include = ["src"]
test = ["tests"]
```

You can install all pip dependencies at once using:

```bash
# Create venv and install all pip dependencies
threadon venv new .venv
threadon pipenv sync
```

Or install individual packages:

```bash
threadon pip --location .venv install requests>=2.28.0
```

## Running the Example

```bash
# Run the example
threadon --run -I compiler/stdlib examples/21_python_pandas/main.th
```

## Using Python Packages in Threadon

### 1. Import a Python Package

```threadon
import python.requests as req

def main() -> Int32
    # Use the package
    response = req.get("https://api.example.com/data")
    return 0
```

### 2. Using PyClass and PyFunction

Python objects are represented as opaque handles (String) in Threadon:

- **PyClass**: Represents a Python class instance
- **PyFunction**: Represents a Python callable

```threadon
import python.some_package

def main() -> Int32
    # Create a Python object
    obj: String = python.some_package.SomeClass()
    
    # Call methods if defined in manifest
    result: String = obj.some_method()
    return 0
```

### 3. Generating Manifests for Python Packages

To use a Python package, you need to generate a manifest that describes its API:

```bash
# Scan for installed packages
threadon python scan --location .venv

# List available packages
threadon python list --location .venv

# Generate manifest for a package
threadon python manifest pandas --location .venv > pandas.manifest

# Import the package in Threadon
threadon python import pandas --location .venv
```

### 4. Using Pandas DataFrames

Once you have generated the manifest for pandas:

```threadon
import python.pandas as pd

def main() -> Int32
    # Create DataFrame using pandas helper
    df: String = pd.DataFrame(
        [["Alice", "25", "NYC"], ["Bob", "30", "LA"]],
        "",
        ["name", "age", "city"],
        "",
        False
    )
    
    # Use DataFrame methods
    print(df.head(2))
    print(df.describe())
    
    grouped = df.groupby("city")
    print(grouped)
    return 0
```

## CLI Commands Reference

| Command | Description |
|---------|-------------|
| `threadon venv new [path]` | Create a new virtual environment |
| `threadon venv activate [path]` | Print activation command |
| `threadon pip [args] [--location path]` | Run pip in venv |
| `threadon pipenv new [path]` | Create venv and upgrade pip |
| `threadon pipenv install [args]` | Install packages |
| `threadon pipenv sync` | Install from requirements.txt |
| `threadon python scan [--location path]` | Scan for packages |
| `threadon python list [--location path]` | List installed packages |
| `threadon python manifest <pkg> [--location path]` | Generate manifest |
| `threadon python import <pkg> [--location path]` | Verify package import |

## Notes

- Python objects are passed as opaque handles (String) between Threadon and Python
- The manifest defines the API surface (classes, methods, functions) available in Threadon
- For complex types like pandas DataFrames, the manifest needs to be generated from the actual Python package
- Use `threadon python manifest <package>` to auto-generate manifests from installed packages

## Troubleshooting

1. **Module not found**: Run `threadon python scan` to populate the package cache
2. **Manifest generation fails**: Ensure the package is installed in the venv
3. **Type errors**: Check that the manifest correctly describes the Python API
4. **Missing methods**: Regenerate the manifest after installing new package versions