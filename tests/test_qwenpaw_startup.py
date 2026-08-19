import asyncio

import pytest

from pawbench.agents.impl.qwenpaw_agent import QwenPawAgent


class FakeEnv:
    def __init__(self, result: dict[str, object]) -> None:
        self.result = result
        self.writes: list[tuple[str, str]] = []
        self.commands: list[str] = []

    async def write_file(self, path: str, content: str) -> bool:
        self.writes.append((path, content))
        return True

    async def execute_command(
        self, command: str, timeout: int | None = None
    ) -> dict[str, object]:
        self.commands.append(command)
        return self.result


def test_qwenpaw_startup_failure_is_fatal_and_includes_log() -> None:
    env = FakeEnv(
        {
            "success": False,
            "returncode": 1,
            "stdout": "[qwenpaw-server] ERROR\nImportError: incompatible ACP",
            "stderr": "",
        }
    )
    agent = QwenPawAgent()
    agent._api_key = "test-key"
    agent._base_url = "http://model.invalid/v1"

    with pytest.raises(RuntimeError, match="ImportError: incompatible ACP"):
        asyncio.run(agent._start_server(env))

    assert env.writes[0][0] == "/tmp/qwenpaw_start.py"
    assert "exit 1" in env.commands[0]


def test_qwenpaw_startup_success_returns_normally() -> None:
    env = FakeEnv({"success": True, "returncode": 0, "stdout": "ready", "stderr": ""})
    agent = QwenPawAgent()
    agent._api_key = "test-key"
    agent._base_url = "http://model.invalid/v1"

    asyncio.run(agent._start_server(env))


class InstallEnv:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def execute_command(
        self, command: str, timeout: int | None = None
    ) -> dict[str, object]:
        self.commands.append(command)
        if command.startswith("command -v"):
            return {"success": True, "returncode": 0, "stdout": "/usr/local/bin/qwenpaw\n"}
        if "importlib.metadata" in command:
            return {"success": True, "returncode": 0, "stdout": "1.1.3 0.12.0\n"}
        if command.startswith("pip install"):
            return {"success": False, "returncode": 1, "stdout": "", "stderr": "resolver failed"}
        return {"success": True, "returncode": 0, "stdout": ""}


def test_qwenpaw_install_pins_acp_and_propagates_pip_failure() -> None:
    env = InstallEnv()
    agent = QwenPawAgent()

    with pytest.raises(RuntimeError, match="agent-client-protocol==0.10.1"):
        asyncio.run(agent.install(env))

    pip_command = next(command for command in env.commands if command.startswith("pip install"))
    assert "'qwenpaw==1.1.3'" in pip_command
    assert "'agent-client-protocol==0.10.1'" in pip_command
    assert "| tail" not in pip_command
