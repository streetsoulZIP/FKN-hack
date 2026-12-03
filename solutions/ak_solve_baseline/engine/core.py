from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


SUPPORTED_SUFFIXES = {".py", ".cpp", ".cc", ".cxx"}


class BaselineError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProblemTarget:
    problem_id: int
    wrong_id: int
    statement: Path
    reference: Path
    wrong: Path

    @property
    def pair(self) -> str:
        return f"{self.problem_id}-{self.wrong_id}"

    def source_hashes(self) -> dict[str, str]:
        return {
            "statement": file_sha256(self.statement),
            "reference": file_sha256(self.reference),
            "wrong": file_sha256(self.wrong),
        }


@dataclass(frozen=True)
class Execution:
    status: str
    returncode: int | None
    stdout: bytes
    stderr: bytes
    elapsed_seconds: float
    truncated_stdout: bool = False
    truncated_stderr: bool = False

    def record(self) -> dict:
        data = asdict(self)
        data["stdout"] = self.stdout.decode("utf-8", errors="replace")
        data["stderr"] = self.stderr.decode("utf-8", errors="replace")
        return data


@dataclass(frozen=True)
class CandidateCheck:
    verdict: str
    accepted: bool
    reference: Execution
    wrong: Execution | None
    detail: str

    def record(self) -> dict:
        return {
            "verdict": self.verdict,
            "accepted": self.accepted,
            "detail": self.detail,
            "reference": self.reference.record(),
            "wrong": self.wrong.record() if self.wrong else None,
        }


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _find_source(problem_dir: Path, stem: str) -> Path:
    matches = [
        path
        for path in problem_dir.glob(f"{stem}.*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    ]
    if len(matches) != 1:
        raise BaselineError(
            f"Expected one source for {stem} in {problem_dir}, found {len(matches)}"
        )
    return matches[0]


def load_target(problems_root: Path, problem_id: int, wrong_id: int) -> ProblemTarget:
    if problem_id < 1 or wrong_id < 1:
        raise BaselineError("Problem and wrong-solution IDs must be positive")
    problem_dir = problems_root / str(problem_id)
    statement = problem_dir / "statement.md"
    if not statement.is_file():
        raise BaselineError(f"Problem statement not found: {statement}")
    return ProblemTarget(
        problem_id=problem_id,
        wrong_id=wrong_id,
        statement=statement,
        reference=_find_source(problem_dir, f"{problem_id}-correct"),
        wrong=_find_source(problem_dir, f"{problem_id}-{wrong_id}"),
    )


def normalized_output(value: bytes) -> list[bytes]:
    return value.split()


class ProgramRunner:
    def __init__(
        self,
        cache_dir: Path,
        timeout_seconds: float = 3.0,
        max_output_bytes: int = 256 * 1024,
        compiler: str | None = None,
    ) -> None:
        self.cache_dir = cache_dir
        self.timeout_seconds = timeout_seconds
        self.max_output_bytes = max_output_bytes
        self.compiler = compiler or self._discover_compiler()

    @staticmethod
    def _discover_compiler() -> str | None:
        for name in ("g++", "clang++"):
            if path := shutil.which(name):
                return path
        return None

    def prepare(self, source: Path) -> list[str]:
        suffix = source.suffix.lower()
        if suffix == ".py":
            return [sys.executable, str(source)]
        if suffix not in {".cpp", ".cc", ".cxx"}:
            raise BaselineError(f"Unsupported solution language: {source}")
        if not self.compiler:
            raise BaselineError(
                "C++ compiler not found. Install g++ or clang++, or pass --compiler."
            )
        return [str(self._compile_cpp(source))]

    def _compiler_identity(self) -> bytes:
        assert self.compiler
        result = subprocess.run(
            [self.compiler, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=False,
        )
        return result.stdout.splitlines()[0] if result.stdout else self.compiler.encode()

    def _compile_cpp(self, source: Path) -> Path:
        assert self.compiler
        digest = hashlib.sha256()
        digest.update(source.read_bytes())
        digest.update(self._compiler_identity())
        digest.update(b"-std=c++17 -O2 -pipe")
        executable = self.cache_dir / f"{source.stem}-{digest.hexdigest()[:16]}.exe"
        if executable.is_file():
            return executable

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = executable.with_suffix(executable.suffix + ".tmp")
        command = [
            self.compiler,
            "-std=c++17",
            "-O2",
            "-pipe",
            str(source),
            "-o",
            str(temporary),
        ]
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=45,
            check=False,
        )
        if result.returncode:
            message = result.stderr.decode("utf-8", errors="replace")[-4000:]
            raise BaselineError(f"Failed to compile {source.name}:\n{message}")
        temporary.replace(executable)
        return executable

    def run(self, source: Path, test_input: bytes) -> Execution:
        command = self.prepare(source)
        started = time.perf_counter()
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run(
                    command,
                    input=test_input,
                    stdout=stdout,
                    stderr=stderr,
                    timeout=self.timeout_seconds,
                    check=False,
                    creationflags=(
                        subprocess.CREATE_NO_WINDOW
                        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW")
                        else 0
                    ),
                )
                status = "ok" if result.returncode == 0 else "runtime_error"
                returncode = result.returncode
            except subprocess.TimeoutExpired:
                status = "timeout"
                returncode = None

            elapsed = time.perf_counter() - started
            out, truncated_out = self._read_limited(stdout)
            err, truncated_err = self._read_limited(stderr)
        return Execution(
            status=status,
            returncode=returncode,
            stdout=out,
            stderr=err,
            elapsed_seconds=elapsed,
            truncated_stdout=truncated_out,
            truncated_stderr=truncated_err,
        )

    def _read_limited(self, stream) -> tuple[bytes, bool]:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(0)
        return stream.read(self.max_output_bytes), size > self.max_output_bytes

    def check(self, target: ProblemTarget, test_input: bytes) -> CandidateCheck:
        reference = self.run(target.reference, test_input)
        if reference.status != "ok":
            return CandidateCheck(
                verdict="INVALID",
                accepted=False,
                reference=reference,
                wrong=None,
                detail=f"Reference solution finished with {reference.status}",
            )

        wrong = self.run(target.wrong, test_input)
        if wrong.status == "timeout":
            return CandidateCheck("TLE", True, reference, wrong, "Checked program timed out")
        if wrong.status == "runtime_error":
            return CandidateCheck(
                "RE", True, reference, wrong, "Checked program exited with an error"
            )
        if normalized_output(reference.stdout) != normalized_output(wrong.stdout):
            return CandidateCheck("WA", True, reference, wrong, "Normalized outputs differ")
        return CandidateCheck("SAME", False, reference, wrong, "Outputs are equal")
