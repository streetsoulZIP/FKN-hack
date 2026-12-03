"""Task-local input checks and differential execution for the baseline."""

from __future__ import annotations

from collections import deque
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess


SUPPORTED_PROBLEMS = {1, 2, 4, 5, 6, 7, 8, 9}
MSVC_BITS_HEADER = """#pragma once
#include <algorithm>
#include <array>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <deque>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <numeric>
#include <queue>
#include <set>
#include <stack>
#include <string>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>
"""

from core import BaselineError, CandidateCheck, Execution, ProblemTarget, ProgramRunner, normalized_output  # noqa: E402


class InvalidInput(ValueError):
    pass


def _ints(data: bytes) -> list[int]:
    try:
        tokens = data.decode("ascii").split()
        if any(not token.lstrip("-").isdigit() for token in tokens):
            raise ValueError
        return [int(token) for token in tokens]
    except (UnicodeDecodeError, ValueError) as error:
        raise InvalidInput("ожидались целые числа в ASCII") from error


def _count(values: list[int], expected: int) -> None:
    if len(values) != expected:
        raise InvalidInput(f"ожидалось {expected} чисел, получено {len(values)}")


def _range(value: int, low: int, high: int, name: str) -> None:
    if not low <= value <= high:
        raise InvalidInput(f"{name}: допустимый диапазон {low}..{high}")


def _lines(data: bytes, counts: list[int]) -> None:
    lines = data.splitlines()
    if len(lines) != len(counts):
        raise InvalidInput(f"ожидалось {len(counts)} строк")
    for line, count in zip(lines, counts):
        _count(_ints(line), count)


def validate_input(problem: int, data: bytes) -> None:
    """Raise on a broken documented input contract; unknown tasks are unverified."""
    if problem not in SUPPORTED_PROBLEMS:
        raise InvalidInput(f"для задачи {problem} нет проверенного валидатора/checker")
    if not data or len(data) > 1_048_576 and problem == 9:
        raise InvalidInput("пустой вход или превышен лимит 1 МБ")

    if problem == 9:
        lines = data.splitlines()
        if not lines:
            raise InvalidInput("нет числа запросов")
        header = _ints(lines[0])
        _count(header, 1)
        n = header[0]
        _range(n, 1, 1_000_000, "N")
        if len(lines) != n + 1:
            raise InvalidInput(f"ожидалось {n} строк запросов")
        for line in lines[1:]:
            token = line.strip()
            digits = token[1:] if token.startswith(b"-") else token
            if not digits or not digits.isdigit():
                raise InvalidInput("запрос должен быть целым числом")
            if len(token.lstrip(b"-")) > 5000:
                raise InvalidInput("запрос длиннее 5000 цифр")
        return

    v = _ints(data)
    if problem == 1:
        _lines(data, [5])
        _count(v, 5)
        for i, value in enumerate(v, 1):
            _range(value, 1, 1_000_000, f"число {i}")
        return
    if problem == 2:
        _lines(data, [1, 1])
        _count(v, 2)
        for i, value in enumerate(v, 1):
            _range(value, 1, 1_000_000_000, f"число {i}")
        return
    if problem == 4:
        if len(v) < 2:
            raise InvalidInput("нет N и M")
        n, capacity = v[:2]
        _range(n, 1, 100, "N")
        _range(capacity, 1, 10_000, "M")
        _lines(data, [2, n, n])
        _count(v, 2 + 2 * n)
        for value in v[2:]:
            _range(value, 1, 100, "масса или стоимость")
        return
    if problem == 5:
        if not v:
            raise InvalidInput("нет N")
        n = v[0]
        _range(n, 1, 1000, "N")
        _lines(data, [1] + [4] * n)
        _count(v, 1 + 4 * n)
        for i, value in enumerate(v[1:]):
            _range(value, 0, 23 if i % 2 == 0 else 59, "час или минута")
        return
    if problem == 6:
        _lines(data, [1, 31])
        _count(v, 32)
        for i, value in enumerate(v):
            _range(value, 1, 1_000_000_000, "M" if i == 0 else "a_i")
        return
    if problem == 7:
        if not v:
            raise InvalidInput("нет K")
        k = v[0]
        _range(k, 1, 100, "K")
        _lines(data, [1, k])
        _count(v, 1 + k)
        scores = v[1:]
        for score in scores:
            _range(score, 0, 2 * (k - 1), "очки")
        if scores != sorted(scores, reverse=True) or sum(scores) != k * (k - 1):
            raise InvalidInput("очки не соответствуют порядку или общей сумме")
        subtotal = 0
        for size, score in enumerate(reversed(scores), 1):
            subtotal += score
            if subtotal < size * (size - 1):
                raise InvalidInput("очки не соответствуют возможному турниру")
        return
    if len(v) < 4:
        raise InvalidInput("нет размеров графа и вершин S, T")
    n, m = v[:2]
    _range(n, 2, 100_000, "N")
    _range(m, 1, 100_000, "M")
    _lines(data, [2] + [2] * m + [2])
    _count(v, 2 + 2 * m + 2)
    graph = [[] for _ in range(n)]
    for i in range(2, 2 + 2 * m, 2):
        a, b = v[i:i + 2]
        _range(a, 1, n, "A_i")
        _range(b, 1, n, "B_i")
        if a == b:
            raise InvalidInput("петля запрещена")
        graph[a - 1].append(b - 1)
        graph[b - 1].append(a - 1)
    s, t = v[-2:]
    _range(s, 1, n, "S")
    _range(t, 1, n, "T")
    if s == t:
        raise InvalidInput("S и T должны различаться")
    seen = {0}
    queue = deque([0])
    while queue:
        for neighbor in graph[queue.popleft()]:
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    if len(seen) != n:
        raise InvalidInput("граф не связен")


def _valid_tournament_output(data: bytes, output: bytes) -> bool:
    values = _ints(data)
    k, scores = values[0], values[1:]
    try:
        matrix = _ints(output)
    except InvalidInput:
        return False
    if len(matrix) != k * k:
        return False
    for i in range(k):
        if matrix[i * k + i] != 0 or sum(matrix[i * k:(i + 1) * k]) != scores[i]:
            return False
        for j in range(k):
            value = matrix[i * k + j]
            if not 0 <= value <= 2 or (i != j and value + matrix[j * k + i] != 2):
                return False
    return True


class ValidatingRunner(ProgramRunner):
    @staticmethod
    def _discover_compiler() -> str | None:
        for name in ("g++", "clang++"):
            if path := shutil.which(name):
                return path
        vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
        if not vswhere.is_file():
            return None
        found = subprocess.run(
            [str(vswhere), "-products", "*", "-requires",
             "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        for installation in found.stdout.splitlines():
            tools = Path(installation) / "VC" / "Tools" / "MSVC"
            for version in sorted(tools.glob("*"), reverse=True):
                compiler = version / "bin" / "Hostx64" / "x64" / "cl.exe"
                if compiler.is_file():
                    return str(compiler)
        return None

    def _compile_cpp(self, source: Path) -> Path:
        if not self.compiler or Path(self.compiler).name.lower() != "cl.exe":
            return super()._compile_cpp(source)
        compiler = Path(self.compiler)
        vcvars = compiler.parents[6] / "Auxiliary" / "Build" / "vcvars64.bat"
        if not vcvars.is_file():
            raise BaselineError(f"Не найдено окружение MSVC: {vcvars}")
        source_bytes = source.read_bytes()
        # MSVC rejects this unused empty helper, while the platform compiler accepts it.
        # Its call count is checked before adding a return in a private compilation copy.
        source_patch = b""
        if source.name == "7-5.cpp":
            code = source_bytes.decode("utf-8")
            pattern = r"bool check\(vector<vector<int>>&table, vector<int>&res\)\s*\{\s*\}"
            if code.count("check(") != 1:
                raise BaselineError("Нельзя адаптировать 7-5.cpp для MSVC с сохранением семантики")
            code, replacements = re.subn(pattern, "bool check(vector<vector<int>>&table, vector<int>&res) { return false; }", code)
            if replacements != 1:
                raise BaselineError("Неожиданная версия 7-5.cpp")
            source_patch = code.encode("utf-8")
        digest = hashlib.sha256(source_bytes + source_patch + str(compiler.stat().st_mtime_ns).encode()
                                + MSVC_BITS_HEADER.encode()
                                + b"/std:c++17 /O2 /EHsc").hexdigest()[:16]
        executable = (self.cache_dir / f"{source.stem}-{digest}.exe").resolve()
        if executable.is_file():
            return executable
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if not hasattr(self, "_msvc_env"):
            environment_script = (self.cache_dir / "msvc-env.cmd").resolve()
            environment_script.write_text(
                f'@echo off\ncall "{vcvars}" >nul\nif errorlevel 1 exit /b 1\nset\n',
                encoding="ascii",
            )
            initialized = subprocess.run(
                ["cmd.exe", "/d", "/c", str(environment_script)],
                capture_output=True, timeout=20, check=False,
            )
            if initialized.returncode:
                detail = initialized.stderr.decode("mbcs", errors="replace")[-500:]
                raise BaselineError(f"Не удалось инициализировать MSVC ({initialized.returncode}): {detail}")
            env = os.environ.copy()
            for line in initialized.stdout.decode("mbcs", errors="replace").splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    if key:
                        env[key] = value
            self._msvc_env = env
        temporary = executable.with_suffix(".tmp.exe")
        obj = executable.with_suffix(".obj")
        include = (self.cache_dir / "include").resolve()
        bits = include / "bits"
        bits.mkdir(parents=True, exist_ok=True)
        (bits / "stdc++.h").write_text(MSVC_BITS_HEADER, encoding="ascii")
        compilation_source = source.resolve()
        if source_patch:
            compilation_source = self.cache_dir.resolve() / f"{source.stem}-{digest}.cpp"
            compilation_source.write_bytes(source_patch)
        result = subprocess.run(
            [str(compiler), "/nologo", "/std:c++17", "/O2", "/EHsc",
             f"/I{include}", f"/Fo{obj}", f"/Fe{temporary}", str(compilation_source)],
            cwd=self.cache_dir, env=self._msvc_env, capture_output=True, timeout=45, check=False,
        )
        if result.returncode:
            message = (result.stdout + result.stderr).decode("mbcs", errors="replace")[-2000:]
            raise BaselineError(f"Ошибка компиляции {source.name}: {message}")
        temporary.replace(executable)
        obj.unlink(missing_ok=True)
        return executable

    def check(self, target: ProblemTarget, test_input: bytes) -> CandidateCheck:
        try:
            validate_input(target.problem_id, test_input)
        except InvalidInput as error:
            skipped = Execution("not_run", None, b"", b"", 0.0)
            return CandidateCheck("INVALID_INPUT", False, skipped, None, str(error))

        reference = self.run(target.reference, test_input)
        if reference.status != "ok" or reference.truncated_stdout:
            return CandidateCheck("REFERENCE_ERROR", False, reference, None, reference.status)
        if target.problem_id == 7 and not _valid_tournament_output(test_input, reference.stdout):
            return CandidateCheck("CHECKER_ERROR", False, reference, None, "эталон не прошёл checker")
        wrong = self.run(target.wrong, test_input)
        if wrong.status == "timeout":
            return CandidateCheck("LOCAL_TIMEOUT", False, reference, wrong, "локальный wall-clock timeout")
        if wrong.truncated_stdout:
            return CandidateCheck("OUTPUT_LIMIT", False, reference, wrong, "вывод обрезан")
        if wrong.status == "runtime_error":
            return CandidateCheck("RE", True, reference, wrong, "ошибка исполнения проверяемой программы")
        if target.problem_id == 7:
            if not _valid_tournament_output(test_input, wrong.stdout):
                return CandidateCheck("WA", True, reference, wrong, "таблица не прошла checker")
            return CandidateCheck("SAME", False, reference, wrong, "обе таблицы допустимы")
        if normalized_output(reference.stdout) != normalized_output(wrong.stdout):
            return CandidateCheck("WA", True, reference, wrong, "ответы различаются")
        return CandidateCheck("SAME", False, reference, wrong, "ответы совпадают")
