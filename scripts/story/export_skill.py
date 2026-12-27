from dataclasses import dataclass
from pathlib import Path
import shlex
from textwrap import dedent
from zipimport import zipimporter

from contracts import Failure, Result, Success
from local_git import ReviewError


@dataclass(frozen=True, slots=True)
class ExportSkillRequest:
    shell: str
    output: Path | None


class ExportSkillUseCase:
    def Execute(self, request: ExportSkillRequest) -> Result[str | Path]:
        # Quote the actual app location for the selected shell.
        try:
            content = self._skill(request.shell)
            if request.output is None:
                return Success(content)

            # Verify the bytes without overwriting an existing skill.
            self._save(request.output, content.encode("utf8"))
        except (OSError, ReviewError, ValueError) as error:
            return Failure.from_error(error)

        return Success(request.output)

    def _skill(self, shell: str) -> str:
        if isinstance(__loader__, zipimporter):
            source = self._packaged_skill(__loader__)
            app = Path(__loader__.archive).absolute()
        else:
            app = Path(__file__).resolve().parents[1] / "server.py"
            source = (app.parents[1] / "peekcub" / "SKILL.md").read_text(encoding="utf8")

        if shell == "bash":
            literal = shlex.quote(app.as_posix())
            return source.replace("```powershell", "```bash").replace('"PeekCub.pyzw"', literal)

        literal = "'" + str(app).replace("'", "''") + "'"
        return source.replace('"PeekCub.pyzw"', literal)

    def _packaged_skill(self, loader: zipimporter) -> str:
        try:
            return loader.get_data("peekcub/SKILL.md").decode("utf8")
        except OSError:
            # The pre-rename updater can only include the template at its historical path.
            legacy = loader.get_data("peekclub/SKILL.md").decode("utf8")
            template = dedent(legacy.partition("\n\n")[2])
            if not template.startswith("---\nname: peekcub\n"):
                raise ReviewError("This app is missing its PeekCub skill. Install the latest update.")
            return template

    def _save(self, output: Path, data: bytes) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            with output.open("xb") as target:
                target.write(data)
        except FileExistsError:
            if not output.is_file() or output.stat().st_size != len(data) or output.read_bytes() != data:
                raise ReviewError("This skill file already exists. Choose a new path or merge your changes manually.")
        if output.read_bytes() != data:
            raise ReviewError("Could not verify the generated skill file.")
