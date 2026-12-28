# EVS Automation for Python

Python automation API for [Earth Volumetric Studio](https://www.ctech.com/products/earth-volumetric-studio/),
a commercial product of [C Tech Development Corporation](https://ctech.com).

This library provides a workflow for controlling EVS from any Python 3 environment.
Care has been taken to enable the same functionality as the internal Python API, as well
as additional features specifically intended to function from automated workflows.

## Features

- **Process Management**: Start new, or connect to existing EVS processes, and automate actions
- **Full EVS Python API**: The evs.* Python functions have all been ported, so scripts written inside EVS can be migrated to work via automation with few, minor changes.
- **New API Additions**: Additional API functions are available, including loading .evs applications, running existing Python scripts, and shutting down EVS

## Requirements

- **Windows** (uses Win32 APIs for communication with EVS)
- **Python 3.12+**
- **Earth Volumetric Studio 2026.3+**

## Installation

```bash
pip install evs-automation
```

Dependencies (`pywin32`, `psutil`, `packaging`) are installed automatically.

## Quick Start

```python
import evs_automation

try:
    # Launch a new EVS process
    with evs_automation.start_new() as evs:
        # Load an application
        evs.load_application('C:\\Projects\\my application.evs')

        # Note that the syntax below is identical to the internal EVS Python script syntax

        # Instance a titles module and set the title
        newmodule = evs.instance_module('titles', 'titles', 363, 679)
        evs.connect(newmodule, 'Output Object', 'viewer', 'Objects')
        evs.set_module(newmodule, 'Properties', 'Title', 'Title added from script')
        evs.set_module(newmodule, 'Positioning', 'Anchor Side', 0)

        # Execute a Python script
        evs.execute_python_script('C:\\Projects\\export_data.py')

        # EVS (by default) will shut down at this point automatically
except Exception as e:
    print(f"Received exception: {e}")
```

## Pausing and Updating Modules

Scripts can use the same Pause Modules, Resume Modules and Update Modules commands as the toolbar of the
Application window, so many settings can be changed before the modules run once:

```python
import evs_automation

with evs_automation.start_new() as evs:
    # Open the application without running its modules (the same as Open Paused)
    evs.load_application('C:\\Projects\\my application.evs', paused=True)

    evs.set_module('3d estimation', 'Krig Settings', 'Reach', {'Linked': False, 'Value': 500.0})
    evs.set_module('plume', 'Data Processing', 'Subsetting Level', 1.0)

    # Resume the modules, then run the ones that are out of date
    evs.resume_modules()
    evs.update_modules()
```

In an application that is already open, `pause_modules()` does the same before the changes.

| Method | Description |
|---|---|
| `pause_modules(modules=None)` | Pauses the named modules, or all modules. Returns the names of the modules it paused. |
| `resume_modules(modules=None)` | Resumes the named modules, or all modules. Runs nothing. Returns the names of the modules it resumed. |
| `update_modules(modules=None)` | Runs the out-of-date modules (the named ones and the modules upstream of them, or all) and returns when they have run. Returns the names of the modules still out of date. |
| `get_paused_modules()` | Names of the paused modules. |
| `get_out_of_date_modules()` | Names of the modules that are out of date (shown in orange). |
| `can_pause_module(module)` | Whether a module can be paused (it has an Execute button). |

`modules` is the name of one module or a list of names. These methods need a version of EVS that supports
per-module pausing; an older version raises an error that says so.

## Names Instead of Text

Fixed values have enumerations, which editors complete: `Severity`, `ProblemCode`, `ProblemSource` and
`TemplateSetting`. Each member equals its text, so `'error'` works as well as `Severity.ERROR`:

```python
from evs_automation import ProblemCode, TemplateSetting

for problem in evs.get_load_problems():
    if problem.code == ProblemCode.FILE:
        print(problem.text)

evs.save_application_template('C:\\Projects\\template.evs',
                              keep_settings=[TemplateSetting.Z_SCALE, TemplateSetting.EXPLODE])
```

The methods that open, save or run a file take a `pathlib.Path` as well as text.

## Checking Applications Without Starting EVS

The `evs_automation.tools` module checks and migrates application files with the command-line tool of an EVS
installation. It starts no EVS and never changes the file it reads:

```python
from evs_automation import tools

result = tools.validate_application('C:\\Projects\\my application.evs')
for problem in result.problems:
    print(problem)

info = tools.get_application_info('C:\\Projects\\old application.evs')
if info.status == tools.FormatStatus.OLDER:
    tools.migrate_application('C:\\Projects\\old application.evs', 'C:\\Projects\\new application.evs')
```

| Function | Description |
|---|---|
| `get_application_info(path)` | The format of a file (a `FormatStatus`: `CURRENT`, `OLDER`, `NEWER` or `UNREADABLE`) and the EVS version that saved it. |
| `validate_application(path)` | The problems of an application, and what cannot be checked without running it. |
| `validate_network(network, application_folder)` | The same for a network that is not in a file yet. |
| `migrate_application(source, destination)` | Brings an application to the current format and writes it to a file. |

These functions need a version of EVS that includes `EvsDataTools` with these commands; an older version raises an
error that says so.

## Contributing

Thank you for considering contributing to this project! We welcome all contributions, from minor fixes to major features. To ensure effective and smooth collaboration, please follow these guidelines:

### Contributing Code

1. Check and Open Issues: Before contributing, please check if there are existing issues on GitHub related to your problem or suggestion. If not, open a new one and share the details.

2. Pull Requests: If you want to make changes, first fork the repository, create a branch for your topic, and then submit a pull request. In your pull request, clearly explain what changes you made and why.

3. Code Review: The project maintainers will review your pull request. If there are any comments, please respond to them actively.

### Code of Conduct

We aim to provide all contributors and maintainers with a safe and positive experience. Therefore, we ask you to follow this code of conduct, which is based on the Contributor Covenant:

- Respect Each Other: Treat everyone working on the project respectfully, regardless of background.

- Promote Inclusivity: Actively promote inclusivity and welcome diverse perspectives.

- Maintain a Harassment-Free Environment: Avoid any behavior seen as harassment and maintain a harassment-free environment.

## License

evs-automation is licensed under the MIT License. See [LICENSE](https://github.com/C-Tech-Development-Corp/python_evs_automation?tab=MIT-1-ov-file#readme) for more details.
