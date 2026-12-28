"""
Works with EVS application files without starting EVS.

These functions run EvsDataTools, the command-line tool of an EVS installation. They need no EvsProcess.
"""

import json
import os
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from evs_automation._core import Problem, ProblemList, _problem_list, find_install_path

__all__ = [
    "ApplicationInfo",
    "FormatStatus",
    "ToolError",
    "UncheckedItem",
    "ValidationResult",
    "get_application_info",
    "migrate_application",
    "validate_application",
    "validate_network",
]

class FormatStatus(StrEnum):
    """The format of a file, compared with the one the tool writes. A member equals its text, such as 'older'."""
    CURRENT = 'current'
    OLDER = 'older'
    """Needs a migration"""
    NEWER = 'newer'
    """Saved by a newer EVS than the tool is from"""
    UNREADABLE = 'unreadable'

class ToolError(RuntimeError):
    """
    Raised when the tool cannot do what it was asked to.

    Attributes:
        status: the format of the file, a FormatStatus; None when it was not read
        messages: what the migration of an older application reported before it failed
    """

    def __init__(self, message: str, status: FormatStatus | None = None, messages: Iterable[str] = ()):
        super().__init__(message)
        self.status: FormatStatus | None = status
        self.messages: list[str] = list(messages)

@dataclass(frozen=True)
class ApplicationInfo:
    """
    What an application file is.

    Attributes:
        status: the format of the file, a FormatStatus
        file_version: the version of the file format, such as 261203; None when it is not readable
        current_file_version: the version of the file format that the tool writes
        evs_version: the version of EVS that last saved the file; None when it is not known
        is_template: whether it is an application template
        is_presentation: whether it is an EVS Presentation
        reason: why it is unreadable, or an empty string
    """
    status: FormatStatus
    file_version: float | None
    current_file_version: float
    evs_version: str | None
    is_template: bool
    is_presentation: bool
    reason: str

@dataclass(frozen=True)
class UncheckedItem:
    """
    Something that can only be checked while EVS runs.

    Attributes:
        reason: what is not checked, and why
        module: the name of the module, or an empty string
        port: the name of the port, or an empty string
        category: the category of the property, or an empty string
        property: the name of the property, or an empty string
    """
    reason: str
    module: str
    port: str
    category: str
    property: str

@dataclass(frozen=True)
class ValidationResult:
    """
    The result of checking an application. One without problems can still have modules that do not run.

    Attributes:
        problems: a ProblemList of what is wrong, with the same Problem objects as EvsProcess.get_load_problems
        not_checked: what depends on data or on running modules
        status: the format of the file, FormatStatus.CURRENT or FormatStatus.OLDER. The problems are those after its migration.
        file_version: the version of the file format
        messages: what the migration of an older application reported
    """
    problems: ProblemList[Problem]
    not_checked: list[UncheckedItem]
    status: FormatStatus
    file_version: float
    messages: list[str]

def get_application_info(path: str | os.PathLike[str], preferred_version: str | None = None, prefer_development: bool = False) -> ApplicationInfo:
    """
    Tell which format an application has and which EVS saved it, without checking it.

    Arguments:
        path -- the application (.evs) or presentation (.evsp)

    Keyword Arguments:
        preferred_version -- the EVS version whose tool is used, as for find_install_path (default: the newest)
        prefer_development -- whether to use a development build when there is one (default: False)
    """
    raw = _run(['info', os.fspath(path)], preferred_version, prefer_development)
    return ApplicationInfo(FormatStatus(raw['Status']), raw['FileVersion'], raw['CurrentFileVersion'], raw['EvsVersion'],
                           raw['IsTemplate'], raw['IsPresentation'], raw['Reason'])

def validate_application(path: str | os.PathLike[str], preferred_version: str | None = None, prefer_development: bool = False) -> ValidationResult:
    """
    Check an application (.evs) without starting EVS or changing the file. An older one is migrated in memory.

    Arguments:
        path -- the application

    Keyword Arguments:
        preferred_version -- the EVS version whose tool is used, as for find_install_path (default: the newest)
        prefer_development -- whether to use a development build when there is one (default: False)
    """
    return _validation_result(_run(['validate', os.fspath(path)], preferred_version, prefer_development))

def validate_network(network: str | dict[str, Any], application_folder: str | os.PathLike[str], preferred_version: str | None = None,
                     prefer_development: bool = False) -> ValidationResult:
    """
    Check a network before it is in an application.

    Arguments:
        network -- the network, as JSON text or as a dict. Only text can be checked for repeated names.
        application_folder -- the folder of the application it is for, which its file names are read for

    Keyword Arguments:
        preferred_version -- the EVS version whose tool is used, as for find_install_path (default: the newest)
        prefer_development -- whether to use a development build when there is one (default: False)
    """
    text = network if isinstance(network, str) else json.dumps(network)
    return _validation_result(_run(['validate', '--stdin', '--app-folder', os.fspath(application_folder)], preferred_version, prefer_development, text))

def migrate_application(source: str | os.PathLike[str], destination: str | os.PathLike[str], preferred_version: str | None = None,
                        prefer_development: bool = False) -> list[str]:
    """
    Bring an application (.evs) to the format of the installed EVS and write it to a file. Returns the messages of the migration.

    The EVS version that saved the application cannot open the result.

    Arguments:
        source -- the application
        destination -- the file to write. An existing file is replaced; it can be the source.

    Keyword Arguments:
        preferred_version -- the EVS version whose tool is used, as for find_install_path (default: the newest)
        prefer_development -- whether to use a development build when there is one (default: False)
    """
    raw = _run(['migrate', os.fspath(source), os.fspath(destination)], preferred_version, prefer_development)
    return raw['Messages'] + raw['Warnings']

def _validation_result(raw: dict[str, Any]) -> ValidationResult:
    """Converts the result of the validate command."""
    not_checked = [UncheckedItem(i['Reason'], i['Module'], i['Port'], i['Category'], i['Property']) for i in raw['NotChecked']]
    return ValidationResult(_problem_list(raw), not_checked, FormatStatus(raw['Status']), raw['FileVersion'], raw['Messages'])

def _run(args: list[str], preferred_version: str | None, prefer_development: bool, stdin: str = '') -> dict[str, Any]:
    """Runs a command of the tool and gives its JSON result."""
    folder = find_install_path(preferred_version, prefer_development)
    tool = os.path.join(folder, 'bin', 'system', 'EvsDataTools.exe')
    newer = f'The EVS installation in "{folder}" does not support this. It needs a version of EVS that has the "{args[0]}" command of EvsDataTools.'
    if not os.path.exists(tool):
        raise ToolError(newer)

    completed = subprocess.run([tool, *args, '--json'], input=stdin, capture_output=True, encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise ToolError(completed.stderr.strip() or f'EvsDataTools ended with exit code {completed.returncode} and without a result.') from None
    if not result['Success']:
        # The tool does not know the command
        if completed.returncode == 2 and 'is not recognized' in result['Error']:
            raise ToolError(newer)
        status = result.get('Status')
        raise ToolError(result['Error'], FormatStatus(status) if status else None, result.get('Messages', ()))
    return result
