import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
from typing import Final
import unittest
from zipfile import ZipFile, ZipInfo


ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lint import check


class SourceFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="Lint checks ")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "example.py"

    def _rules(self, source: str, *selected: str) -> list[str]:
        self.path.write_text(dedent(source), encoding="utf-8")
        return [finding.rule for finding in check(self.path) if not selected or finding.rule in selected]


class WorkflowTests(SourceFixture):
    def test_role_names_and_private_helpers(self) -> None:
        # Arrange
        code = """
            class WriteUseCase:
                def execute(self) -> None: ...
            class ReadProcessor:
                def Process(self) -> None: ...
                def other(self) -> None: ...
            class SaveCommand:
                @classmethod
                def create(cls) -> "SaveCommand": ...
                def run(self) -> None: ...
                def _prepare(self) -> None: ...
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-04", "ARCH-04"])

    def test_boundaries_apply_in_private_helpers(self) -> None:
        # Arrange
        code = """
            class SaveUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Save this file
                    return self._save(request)

                def _save(self, request: Request) -> Result[str]:
                    self.other.Execute(request)
                    self.command.run()
                    return self.flow.Orchestrate(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-15", "ARCH-15", "ARCH-15"])

    def test_orchestrators_must_not_call_siblings_or_report(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Path) -> Result[None]:
                    self.command.run()
                    self.other.Orchestrate(request)
                    print("done")
        """

        # Act
        rules = self._rules(code, "ARCH-03", "ARCH-16")

        # Assert
        self.assertEqual(rules, ["ARCH-03", "ARCH-03", "ARCH-16"])

    def test_indirect_calls_through_an_imported_helper(self) -> None:
        # Arrange
        helper = self.path.with_name("helper.py")
        helper.write_text(dedent("""
            def save(request: Request) -> Result[str]:
                return run_step(request)
            def run_step(request: Request) -> Result[str]:
                return worker.Execute(request)
        """), encoding="utf-8")
        code = """
            from helper import save as do_save
            class SaveUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Save the file
                    return do_save(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-15"])

    def test_command_created_by_a_factory_is_still_a_command(self) -> None:
        # Arrange
        code = """
            class SaveUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Delegate the save
                    return SaveCommand.create().run(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-15"])

    def test_only_concrete_collaborators_are_injected(self) -> None:
        # Arrange
        self.path.with_name("contracts.py").touch()
        code = """
            from contracts import UseCase as Operation
            class WatchCommand:
                inspect_live: InspectLiveUseCase
                register: Operation[Registration, str]

                def __init__(self, watch: UseCase[Request, str]) -> None:
                    self.watch = watch

                def run(self, request: Request) -> Result[str]:
                    # Watch this worktree
                    return self.watch.Execute(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-13", "ARCH-13"])

    def test_raw_result_payload_breaks_execute_contract(self) -> None:
        # Arrange
        code = """
            class ReadUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Look up the worktree
                    found = lookup(request)
                    if isinstance(found, Failure):
                        return found
                    return found.value
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-23"])

    def test_local_alias_cannot_hide_an_orchestrator_call(self) -> None:
        # Arrange
        code = """
            class SaveUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Dispatch through the chosen workflow
                    action = self.flow.Orchestrate
                    return action(request)
        """

        # Act
        rules = self._rules(code, "ARCH-15")

        # Assert
        self.assertEqual(rules, ["ARCH-15"])

    def test_checked_private_result_can_be_used_or_returned(self) -> None:
        # Arrange
        code = """
            class ReadUseCase:
                def Execute(self, request: str) -> Result[str]:
                    # Look up the requested file
                    first = self._read(request)
                    if isinstance(first, Failure):
                        return first
                    # Fetch the referenced text
                    return self._read(first.value)

                def _read(self, path: str) -> Result[str]:
                    return Success(path)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_private_result_must_be_guarded_before_accessing_its_value(self) -> None:
        # Arrange
        code = """
            class ReadUseCase:
                def Execute(self, request: str) -> Result[str]:
                    # Look up the requested file
                    found = self._read(request)
                    return Success(found.value)

                def _read(self, path: str) -> Result[str]:
                    return Failure("Missing file")
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_standard_library_run_is_not_a_workflow(self) -> None:
        # Arrange
        code = """
            from asyncio import run
            class RenderUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Generate the view
                    output = run(render(request))
                    return Success(output)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_typed_local_helper_cannot_hide_a_use_case_call(self) -> None:
        # Arrange
        code = """
            class Helper:
                def save(self, request: Request) -> Result[str]:
                    # Save the draft
                    return self.writer.Execute(request)
            class SaveUseCase:
                def Execute(self, request: Request) -> Result[str]:
                    # Save the file
                    helper: Helper = get_helper()
                    return helper.save(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-15"])

    def test_indirect_calls_through_injected_helper_methods(self) -> None:
        # Arrange
        code = """
            class Helper:
                def render(self, request: Request) -> Result[str]:
                    # Hand off to the workflow
                    return self.workflow.Orchestrate(request)
            class SaveUseCase:
                helper: Helper

                def Execute(self, request: Request) -> Result[str]:
                    # Render the preview
                    return self.helper.render(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-15"])

    def test_callbacks_and_batches(self) -> None:
        # Arrange
        code = """
            def run(items: list[str]) -> None:
                submit(worker.Execute)
                submit(lambda: worker.Execute(items))
                for item in items:
                    worker.Execute(item)
                worker.Execute(items)
        """

        # Act
        rules = self._rules(code, "ARCH-19")

        # Assert
        self.assertEqual(rules, ["ARCH-19", "ARCH-19", "ARCH-19"])

    def test_free_handler_cannot_drop_a_result(self) -> None:
        # Arrange
        code = """
            def publish(request: Request) -> None:
                # Publish
                writer.Execute(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_free_handler_labels_its_workflow_call(self) -> None:
        # Arrange
        code = """
            def publish(request: Request) -> Result[str]:
                return writer.Execute(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-25"])

    def test_unlabelled_write_requires_stage_review(self) -> None:
        # Arrange
        code = """
            class WriteUseCase:
                def Execute(self, request: Request) -> Result[None]:
                    # Encode the document
                    data = self._encode(request)
                    self._save(data)
                    return Success(None)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-25"])

    def test_protocol_alias_is_not_an_implementation(self) -> None:
        # Arrange
        code = """
            from typing import Protocol as Interface
            class Reader(Interface):
                def Execute(self, path: Path) -> Result[str]: ...
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_routing_and_ignored_results(self) -> None:
        # Arrange
        code = """
            class CountUseCase:
                def Execute(self, mode: str) -> Result[int]:
                    # Choose the mode
                    if mode != "python":
                        return Success(0)
                    for item in self.items:
                        self._count(item)
            class StepProcessor:
                def Process(self) -> None:
                    # Verify
                    self.verify.Execute()
                    # Save
                    self.save.Execute(self.count.Execute())
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-22", "ARCH-17", "ARCH-21", "ARCH-21", "ARCH-21"])

    def test_nested_if_and_redundant_else(self) -> None:
        # Arrange
        code = """
            def run(value: int) -> int:
                if value:
                    if value > 5:
                        return 5
                    return value
                else:
                    return 0
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["EF-06", "EF-06"])

    def test_check_result_before_delegating(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    # Count
                    report: Result[int] = self.count.Execute(request)
                    # Publish
                    return self.save.Execute(report.value)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_checked_result_can_be_joined_in_a_named_request(self) -> None:
        # Arrange
        code = """
            from dataclasses import dataclass
            @dataclass
            class SaveRequest:
                path: str
                count: int
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    # Count
                    report = self.count.Execute(request)
                    if isinstance(report, Failure):
                        return report

                    publication = SaveRequest(request.state["path"], report.value)
                    # Publish
                    return self.save.Execute(publication)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_checked_result_can_use_a_typed_request_factory(self) -> None:
        # Arrange
        code = """
            from dataclasses import dataclass
            @dataclass
            class SaveRequest:
                count: int

                @classmethod
                def from_count(cls, count: int) -> "SaveRequest":
                    return cls(count)
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    # Count
                    report = self.count.Execute(request)
                    if isinstance(report, Failure):
                        return report

                    publication = SaveRequest.from_count(report.value)
                    # Publish
                    return self.save.Execute(publication)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_a_request_suffix_does_not_authorize_an_arbitrary_calculation(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    change = self.CalculationRequest(request)
                    # Save
                    return self.save.Execute(change)
        """

        # Act
        rules = self._rules(code, "ARCH-24")

        # Assert
        self.assertEqual(rules, ["ARCH-24"])

    def test_nonexistent_failed_attribute_cannot_guard_a_result(self) -> None:
        # Arrange
        code = """
            class SaveProcessor:
                def Process(self, request: Request) -> Result[str]:
                    # Save
                    result = self.save.Execute(request)
                    if result.failed:
                        return result
                    return Success(result.value)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_processor_cannot_return_success_in_a_failure_branch(self) -> None:
        # Arrange
        code = """
            class SaveProcessor:
                def Process(self, request: Request) -> Result[None]:
                    # Save
                    result = self.save.Execute(request)
                    if isinstance(result, Failure):
                        return Success(None)
                    return result
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_guard_cannot_swallow_a_failure(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    # Prepare the change
                    prepared = self.prepare.Execute(request)
                    if isinstance(prepared, Failure):
                        return Success(None)
                    # Publish the result
                    return self.save.Execute(prepared.value)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-21"])

    def test_raw_values_do_not_satisfy_a_result_contract(self) -> None:
        # Arrange
        code = """
            class PublishUseCase:
                def Execute(self, request: Request) -> Result[None]:
                    return None
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-23"])

    def test_execute_must_return_a_result_synchronously(self) -> None:
        # Arrange
        code = """
            class AsyncUseCase:
                async def Execute(self, request: str) -> Result[str]:
                    # Finish the operation
                    return Success(request)
            class EmptyUseCase:
                def Execute(self, request: str) -> Result[str]:
                    pass
            class RawUseCase:
                def Execute(self, request: str) -> Result[str]:
                    return request
            class MissingOutputUseCase:
                def Execute(self, request: str) -> Result[str]:
                    # Finish the operation
                    return Success()
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-23", "ARCH-23", "ARCH-23", "ARCH-23"])

    def test_optional_step_can_share_a_guard_with_its_default(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[None]:
                    verified: Result[None] = Success(None)
                    if request.needs_check:
                        # Verify
                        verified = self.verify.Execute(request.check)
                    if isinstance(verified, Failure):
                        return verified
                    # Publish
                    return self.save.Execute(request.save)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_orchestrator_does_not_hide_work_in_calls_or_helpers(self) -> None:
        # Arrange
        code = """
            class SaveOrchestrator:
                def Orchestrate(self, request: Request) -> Result[str]:
                    if self._eligible(request):
                        # Prepare an empty file
                        return self.empty.Execute(request)
                    # Save the contents
                    return self.save.Execute(request.data.strip())
                def _eligible(self, request: Request) -> bool:
                    return True
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-24", "ARCH-24", "ARCH-24"])

    def test_direct_comments_and_typed_request_are_required(self) -> None:
        # Arrange
        code = """
            class ReadUseCase:
                def Execute(self, path: Path, base: Path) -> str:
                    return path.read_text(encoding="utf-8")  # Read the file
            class ReadCommand:
                def run(self, request: Request) -> Result[str]:
                    # Load the file

                    return self.read.Execute(request)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["ARCH-23", "ARCH-23", "ARCH-25", "ARCH-25"])

    def test_elif_chain_and_scoped_guards(self) -> None:
        # Arrange
        code = """
            if x:
                a()
            elif y:
                b()
            elif z:
                c()
            else:
                def run(flag: bool) -> None:
                    if flag:
                        return
                    subprocess.run(args)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_dependency_typing_and_process_checks(self) -> None:
        # Arrange
        code = """
            from typing import Any as Unknown
            from subprocess import run as execute
            import external_service
            def handle(data, other: Unknown):
                execute(data, shell=True)
                eval(data)
                other.write_text(data)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["PY-02", "PY-04", "PY-04", "PY-07", "PY-03", "PY-03", "PY-05"])

    def test_function_local_import_is_resolved_only_in_that_scope(self) -> None:
        # Arrange
        code = """
            def launch(data: str) -> None:
                import subprocess as helper
                helper.run(data, shell=True)

            def render(helper: Renderer, data: str) -> None:
                helper.run(data, shell=True)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["PY-03"])

    def test_archive_build_metadata_is_local(self) -> None:
        # Arrange
        code = "from _peekcub_version import BUILD"

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_scripts_cannot_load_developer_tools_lazily(self) -> None:
        # Arrange
        self.path = self.path.parent / "scripts" / "server.py"
        self.path.parent.mkdir()
        (self.path.parent / "lint.py").touch()
        code = """
            def run() -> None:
                from lint import check
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["PY-02"])

    def test_detects_mutating_the_input_and_catching_unexpected_failures(self) -> None:
        # Arrange
        code = """
            class PlanUseCase:
                def Execute(self, request: Request) -> Result[None]:
                    # Add a step
                    try:
                        request.steps.append("write")
                        request.values["path"] = "here"
                    except Exception as error:
                        return Failure(str(error))
                    return Success(None)
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["EF-07", "EF-07", "EF-08"])

    def test_rejects_inline_python_and_non_utf8_file_io(self) -> None:
        # Arrange
        code = """
            import subprocess
            import sys
            def run(path: Path) -> None:
                subprocess.run([sys.executable, "-c", "print(1)"])
                path.read_text(encoding="latin1")
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["PY-03", "PY-05"])


class TestStructureTests(SourceFixture):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.path.with_name("test_example.py")

    def test_browser_dependency_cannot_be_required_by_a_fixture(self) -> None:
        # Arrange
        self.path = self.path.with_name("test_dashboard.py")
        code = """
            from playwright.sync_api import sync_playwright

            def test_dashboard():
                pass
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertCountEqual(rules, ["PY-02", "PY-04", "TEST-03"])

    def test_optional_browser_fixture_can_skip_when_unavailable(self) -> None:
        # Arrange
        code = """
            class Fixture:
                def browser_tools(self) -> None:
                    try:
                        from playwright.sync_api import sync_playwright
                    except ImportError:
                        self.skipTest("Optional browser unavailable")
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_nested_resource_scope_preserves_the_three_stages(self) -> None:
        # Arrange
        code = """
            def test_read() -> None:
                with TemporaryDirectory() as directory:
                    # Arrange
                    sut = Reader()

                    # Act
                    data = sut.Execute(directory)

                    # Assert
                    assert [item.name for item in data.value] == []
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_command_instance_in_act_uses_sut(self) -> None:
        # Arrange
        code = """
            def test_show() -> None:
                # Arrange
                operation = StoryCommand()

                # Act
                status = operation.run([])

                # Assert
                assert status == 0
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["TEST-03"])

    def test_subprocess_run_is_not_a_command_under_test(self) -> None:
        # Arrange
        code = """
            import subprocess as process
            def test_show() -> None:
                # Arrange
                args = ["git", "--version"]

                # Act
                status = process.run(args)

                # Assert
                assert status.returncode == 0
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, [])

    def test_assert_label_alone_does_not_verify_anything(self) -> None:
        # Arrange
        code = """
            def test_read() -> None:
                # Arrange
                sut = Reader()

                # Act
                data = sut.Execute(request)

                # Assert
                pass
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["TEST-03"])

    def test_repeated_operations_in_act_are_reported(self) -> None:
        # Arrange
        code = """
            def test_read() -> None:
                # Arrange
                sut = Reader()

                # Act
                results = [sut.Execute(item) for item in requests]

                # Assert
                assert len(results) == 3
        """

        # Act
        rules = self._rules(code)

        # Assert
        self.assertEqual(rules, ["TEST-03"])


class CommandTests(SourceFixture):
    def _cli(self, *args: str, ascii_streams: bool = False) -> subprocess.CompletedProcess[str]:
        # Use safe-path mode to let the stream tests override Python's initial encoding
        mode = "-P" if ascii_streams else "-I"
        return subprocess.run(
            [sys.executable, mode, "-S", "-B", str(ROOT / "lint.py"), *args],
            env=dict(os.environ, PYTHONIOENCODING="ascii", PYTHONPATH=""),
            cwd=self.path.parent, capture_output=True, encoding="utf-8", timeout=10,
        )

    def test_top_level_return_is_a_syntax_error_even_with_a_rule_filter(self) -> None:
        # Arrange
        self.path.write_text("return 1\n", encoding="utf-8")

        # Act
        result = self._cli("--rule", "ARCH-04", str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("SyntaxError", result.stdout)
        self.assertIn("outside function", result.stdout)

    def test_redirected_diagnostic_preserves_unicode_path(self) -> None:
        # Arrange
        path = self.path.with_name("資料.py")
        path.write_text("def missing_type(): pass\n", encoding="utf-8")

        # Act
        result = self._cli(str(path), ascii_streams=True)

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("資料.py:1: PY-04", result.stdout)

    def test_redirected_input_error_preserves_unicode_path(self) -> None:
        # Arrange
        path = self.path.with_name("不存在.py")

        # Act
        result = self._cli(str(path), ascii_streams=True)

        # Assert
        self.assertEqual(result.returncode, 2)
        self.assertIn("不存在.py", result.stderr)

    def test_cli_reports_location_without_running_code(self) -> None:
        # Arrange
        self.path.write_text('raise RuntimeError()\nif x:\n    if y:\n        pass\n', encoding="utf-8")

        # Act
        result = self._cli(str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("example.py:3: EF-06", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_review_notes_do_not_fail_by_default(self) -> None:
        # Arrange
        path = self.path.with_name("test_sample.py")
        path.write_text("def test_sample() -> None:\n    assert True\n", encoding="utf-8")

        # Act
        result = self._cli("--json", str(path))

        # Assert
        self.assertEqual(result.returncode, 0)
        data: dict[str, object] = json.loads(result.stdout)
        self.assertEqual(data["reviews"], 1)
        self.assertEqual(data["errors"], 0)

    def test_strict_summary_limits_diagnostics_to_the_selected_rule(self) -> None:
        # Arrange
        path = self.path.with_name("test_sample.py")
        path.write_text("def test_sample():\n    assert True\n", encoding="utf-8")

        # Act
        result = self._cli("--strict", "--summary", "--rule", "TEST-03", ".")

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("TEST-03: 0 errors, 1 review", result.stdout)
        self.assertNotIn("PY-04", result.stdout)

    def test_unknown_rule_is_an_input_error(self) -> None:
        # Arrange
        invalid = "ARCH-999"

        # Act
        result = self._cli("--rule", invalid)

        # Assert
        self.assertEqual(result.returncode, 2)
        self.assertIn("Unsupported rule", result.stderr)

    def test_untyped_graph_module_is_reported(self) -> None:
        # Arrange
        path = self.path.with_name("graph.py")
        path.write_text("def load(tree): pass\n", encoding="utf-8")

        # Act
        result = self._cli("--strict", str(path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("PY-04", result.stdout)

    def test_archive_check_rejects_traversal_links_and_non_app_files(self) -> None:
        # Arrange
        archive = self.path.with_name("preview.pyzw")
        self.path.write_text("pass\n", encoding="utf-8")
        linked = ZipInfo("peekcub/SKILL.md")
        linked.external_attr = stat.S_IFLNK << 16
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("__main__.py", "")
            bundle.writestr("_peekcub_version.py", "")
            bundle.writestr("lint.py", "pass")
            bundle.writestr("lint_rules/archive.py", "pass")
            bundle.writestr("benchmarks/sample.py", "pass")
            bundle.writestr("stories.sqlite3", "data")
            bundle.writestr("__pycache__/test.pyc", "cache")
            bundle.writestr("site-packages/lib.py", "pass")
            bundle.writestr("peekcub/../private.py", "")
            bundle.writestr("tests/test_app.py", "")
            bundle.writestr("README.md", "")
            bundle.writestr(linked, "elsewhere")

        # Act
        result = self._cli("--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("tests/test_app.py", result.stdout)
        self.assertIn("lint.py", result.stdout)
        self.assertIn("lint_rules/archive.py", result.stdout)
        self.assertIn("benchmarks/sample.py", result.stdout)
        self.assertIn("stories.sqlite3", result.stdout)
        self.assertIn("__pycache__/test.pyc", result.stdout)
        self.assertIn("site-packages/lib.py", result.stdout)
        self.assertIn("README.md", result.stdout)
        self.assertIn("peekcub/SKILL.md", result.stdout)
        self.assertIn("peekcub/../private.py", result.stdout)
        self.assertFalse((self.path.parent / "private.py").exists())

    def test_empty_package_shell_is_incomplete(self) -> None:
        # Arrange
        archive = self.path.with_name("empty.pyzw")
        self.path.write_text("pass\n", encoding="utf-8")
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("__main__.py", "")
            bundle.writestr("_peekcub_version.py", "")

        # Act
        result = self._cli("--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("empty or unsafe archive file '__main__.py'", result.stdout)
        self.assertIn("viewer.html", result.stdout)

    def test_missing_viewer_dependency_is_reported(self) -> None:
        # Arrange
        archive = self._incomplete_archive("viewer.py")
        self.path.write_text("pass\n", encoding="utf-8")

        # Act
        result = self._cli("--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("Missing required archive files: viewer.py", result.stdout)
        self.assertIn("1 errors", result.stdout)

    def _incomplete_archive(self, skip: str) -> Path:
        built = self._build()
        incomplete = self.path.with_name("incomplete.pyzw")
        with ZipFile(built) as source, ZipFile(incomplete, "w") as target:
            for name in source.namelist():
                if name != skip:
                    target.writestr(name, source.read(name))
        return incomplete

    def _build(self) -> Path:
        archive = self.path.with_name("release.pyzw")
        subprocess.run([sys.executable, "-I", "-S", "-B", str(ROOT / "scripts/build_app.py"), str(archive)],
                       cwd=self.path.parent, check=True, capture_output=True, timeout=15)
        return archive

    def test_portable_build_passes(self) -> None:
        # Arrange
        archive = self._build()
        self.path.write_text("pass\n", encoding="utf-8")

        # Act
        result = self._cli("--strict", "--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_windows_zip_rejects_additional_documentation(self) -> None:
        # Arrange
        archive = self.path.with_name("release.zip")
        self.path.write_text("pass\n", encoding="utf-8")
        with ZipFile(archive, "w") as release:
            release.write(self._build(), "PeekCub.pyzw")
            release.writestr("Readme.txt", "notes")

        # Act
        result = self._cli("--strict", "--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("only a regular PeekCub.pyzw", result.stdout)

    def test_windows_zip_checks_the_embedded_application(self) -> None:
        # Arrange
        archive = self.path.with_name("release.zip")
        self.path.write_text("pass\n", encoding="utf-8")
        with ZipFile(archive, "w") as release:
            release.write(self._incomplete_archive("story/register.py"), "PeekCub.pyzw")

        # Act
        result = self._cli("--strict", "--archive", str(archive), str(self.path))

        # Assert
        self.assertEqual(result.returncode, 1)
        self.assertIn("Missing required archive files: story/register.py", result.stdout)
