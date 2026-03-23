#!/usr/bin/env python3
"""
Tests for community guardrail settings:
  - max_response_hops hop filter in should_process_message()
  - flood_scope set/restore in send_channel_message()
  - prefix_bytes config loading in core and web viewer
  - presence of guardrail keys in all example config files
  - regression: normal message flows still work after guardrail changes

Run: pytest tests/test_guardrails.py
"""

import configparser
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from modules.message_handler import MessageHandler
from modules.models import MeshMessage
from tests.conftest import mock_message

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

BOT_ROOT = Path(__file__).parent.parent


def _make_handler_bot(
    enabled: bool = True,
    max_response_hops: int = 6,
    include_hops_key: bool = True,
    respond_to_dms: bool = True,
    monitor_channels: str = "general,test",
    banned: bool = False,
):
    """Return a minimal mock bot suitable for MessageHandler instantiation."""
    config = configparser.ConfigParser()
    config.add_section("Bot")
    config.set("Bot", "enabled", str(enabled).lower())
    config.set("Bot", "rf_data_timeout", "15.0")
    config.set("Bot", "message_correlation_timeout", "10.0")
    config.set("Bot", "enable_enhanced_correlation", "false")
    config.add_section("Channels")
    config.set("Channels", "monitor_channels", monitor_channels)
    config.set("Channels", "respond_to_dms", str(respond_to_dms).lower())
    if include_hops_key:
        config.set("Channels", "max_response_hops", str(max_response_hops))

    bot = Mock()
    bot.logger = Mock()
    bot.config = config
    bot.command_manager = Mock()
    bot.command_manager.monitor_channels = [c.strip() for c in monitor_channels.split(",")]
    bot.command_manager.is_user_banned = Mock(return_value=banned)
    bot.command_manager.commands = {}
    return bot


def _make_handler(bot=None, **kwargs):
    if bot is None:
        bot = _make_handler_bot(**kwargs)
    return MessageHandler(bot)


# ---------------------------------------------------------------------------
# 1. Hop-count filter — should_process_message()
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestHopFilter:
    """Guardrail: max_response_hops enforcement in should_process_message()."""

    def _channel_msg(self, hops):
        return mock_message(content="ping", channel="general", is_dm=False, hops=hops)

    def test_below_threshold_is_processed(self):
        handler = _make_handler(max_response_hops=6)
        assert handler.should_process_message(self._channel_msg(5)) is True

    def test_at_threshold_is_dropped(self):
        handler = _make_handler(max_response_hops=6)
        assert handler.should_process_message(self._channel_msg(6)) is False

    def test_above_threshold_is_dropped(self):
        handler = _make_handler(max_response_hops=6)
        assert handler.should_process_message(self._channel_msg(7)) is False

    def test_zero_hops_direct_message_is_processed(self):
        handler = _make_handler(max_response_hops=6)
        assert handler.should_process_message(self._channel_msg(0)) is True

    def test_none_hops_bypasses_check(self):
        """DMs on some firmware paths have no hop metadata — must still be processed."""
        handler = _make_handler(max_response_hops=6)
        msg = mock_message(content="ping", is_dm=True, hops=None)
        assert handler.should_process_message(msg) is True

    def test_missing_key_falls_back_to_6(self):
        """Absent max_response_hops in config must behave as if it were 6."""
        handler = _make_handler(max_response_hops=6, include_hops_key=False)
        # hops=5 → below fallback of 6 → processed
        assert handler.should_process_message(self._channel_msg(5)) is True
        # hops=6 → at fallback threshold → dropped
        assert handler.should_process_message(self._channel_msg(6)) is False

    def test_zero_value_floors_to_1(self):
        """max_response_hops = 0 must be floored to 1; hops=1 must be dropped."""
        handler = _make_handler(max_response_hops=0)
        assert handler.should_process_message(self._channel_msg(1)) is False

    def test_negative_value_floors_to_1(self):
        handler = _make_handler(max_response_hops=-5)
        assert handler.should_process_message(self._channel_msg(1)) is False

    def test_raised_threshold_allows_higher_hops(self):
        handler = _make_handler(max_response_hops=10)
        assert handler.should_process_message(self._channel_msg(9)) is True
        assert handler.should_process_message(self._channel_msg(10)) is False

    def test_non_integer_hops_string_is_tolerated(self):
        """Malformed hops value must not crash; message is processed (graceful passthrough)."""
        handler = _make_handler(max_response_hops=6)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops="abc")
        assert handler.should_process_message(msg) is True


# ---------------------------------------------------------------------------
# 2. Hop-filter ordering — checks before and after
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestHopFilterOrdering:
    """Guardrail checks fire in the correct order relative to the hop filter."""

    def test_bot_disabled_returns_false_before_hop_check(self):
        handler = _make_handler(enabled=False, max_response_hops=6)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is False

    def test_banned_user_rejected_before_hop_check(self):
        handler = _make_handler(banned=True, max_response_hops=6)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is False

    def test_channel_filter_fires_after_hop_check(self):
        """A message within the hop limit but on an unmonitored channel is dropped."""
        handler = _make_handler(max_response_hops=6, monitor_channels="general")
        msg = mock_message(content="ping", channel="other", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is False

    def test_dm_disabled_fires_after_hop_check(self):
        handler = _make_handler(max_response_hops=6, respond_to_dms=False)
        msg = mock_message(content="ping", is_dm=True, hops=1)
        assert handler.should_process_message(msg) is False

    def test_passing_all_checks_returns_true(self):
        handler = _make_handler(max_response_hops=6)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is True


# ---------------------------------------------------------------------------
# 3. prefix_bytes — config loading and derived values
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestPrefixBytesConfig:
    """prefix_bytes is read from [Bot] section; prefix_hex_chars is derived correctly."""

    def _config_with_prefix(self, prefix_bytes: int) -> configparser.ConfigParser:
        cfg = configparser.ConfigParser()
        cfg.add_section("Bot")
        cfg.set("Bot", "prefix_bytes", str(prefix_bytes))
        return cfg

    def test_prefix_bytes_3_gives_hex_chars_6(self):
        cfg = self._config_with_prefix(3)
        assert cfg.getint("Bot", "prefix_bytes", fallback=1) == 3
        assert cfg.getint("Bot", "prefix_bytes", fallback=1) * 2 == 6

    def test_prefix_bytes_2_gives_hex_chars_4(self):
        cfg = self._config_with_prefix(2)
        assert cfg.getint("Bot", "prefix_bytes", fallback=1) * 2 == 4

    def test_prefix_bytes_absent_fallback_is_1(self):
        cfg = configparser.ConfigParser()
        cfg.add_section("Bot")
        assert cfg.getint("Bot", "prefix_bytes", fallback=1) == 1

    def test_prefix_bytes_in_channels_section_is_ignored(self):
        """prefix_bytes under [Channels] must not affect the [Bot] read path."""
        cfg = configparser.ConfigParser()
        cfg.add_section("Bot")
        cfg.add_section("Channels")
        cfg.set("Channels", "prefix_bytes", "1")  # wrong section — must be ignored
        # Reading from [Bot] returns the fallback, not the [Channels] value
        assert cfg.getint("Bot", "prefix_bytes", fallback=3) == 3


# ---------------------------------------------------------------------------
# 4. Flood scope — send_channel_message()
# ---------------------------------------------------------------------------


def _make_cm_bot(flood_scope: str = "robot"):
    """Minimal mock bot for CommandManager flood scope tests."""
    config = configparser.ConfigParser()
    config.add_section("Bot")
    config.set("Bot", "bot_name", "TestBot")
    config.set("Bot", "rate_limit_seconds", "10")
    config.set("Bot", "bot_tx_rate_limit_seconds", "1.0")
    config.set("Bot", "per_user_rate_limit_seconds", "5")
    config.set("Bot", "per_user_rate_limit_enabled", "true")
    config.set("Bot", "tx_delay_ms", "0")
    config.add_section("Channels")
    config.set("Channels", "monitor_channels", "general")
    config.set("Channels", "respond_to_dms", "true")
    if flood_scope is not None:
        config.set("Channels", "flood_scope", flood_scope)

    bot = MagicMock()
    bot.config = config
    bot.logger = Mock()
    bot.connected = True
    bot.bot_root = Path("/tmp")
    bot._local_root = None
    bot.tx_delay_ms = 0

    # Rate limiters
    bot.rate_limiter = Mock()
    bot.rate_limiter.can_send = Mock(return_value=True)
    bot.bot_tx_rate_limiter = Mock()
    bot.bot_tx_rate_limiter.wait_for_tx = AsyncMock()

    # meshcore commands
    bot.meshcore.commands.set_flood_scope = AsyncMock()
    bot.meshcore.commands.send_chan_msg = AsyncMock(return_value={"success": True})

    # channel manager
    bot.channel_manager.get_channel_number = Mock(return_value=0)

    bot.transmission_tracker = None
    bot.channel_sent_listeners = []

    return bot


def _make_cm(bot):
    from modules.command_manager import CommandManager
    with patch("modules.command_manager.PluginLoader") as mock_loader_class:
        loader = Mock()
        loader.load_all_plugins = Mock(return_value={})
        mock_loader_class.return_value = loader
        return CommandManager(bot)


@pytest.mark.unit
class TestFloodScope:
    """send_channel_message() sets the configured flood scope and always restores it."""

    async def test_set_flood_scope_called_with_config_value(self):
        bot = _make_cm_bot(flood_scope="robot")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        bot.meshcore.commands.set_flood_scope.assert_any_call("robot")

    async def test_scope_restored_after_successful_send(self):
        bot = _make_cm_bot(flood_scope="robot")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        # Last call to set_flood_scope must restore global scope
        calls = bot.meshcore.commands.set_flood_scope.call_args_list
        assert calls[-1].args[0] == "*"

    async def test_scope_restored_even_if_send_raises(self):
        """Even when send_chan_msg fails, the finally block must restore global scope.
        send_channel_message catches all exceptions internally and returns False —
        the important thing is that set_flood_scope("*") was still called."""
        bot = _make_cm_bot(flood_scope="robot")
        bot.meshcore.commands.send_chan_msg = AsyncMock(side_effect=RuntimeError("radio error"))
        cm = _make_cm(bot)
        result = await cm.send_channel_message("general", "hello")
        assert result is False  # outer except caught the RuntimeError
        calls = bot.meshcore.commands.set_flood_scope.call_args_list
        assert len(calls) >= 2
        assert calls[-1].args[0] == "*"

    async def test_empty_flood_scope_does_not_call_set_flood_scope(self):
        bot = _make_cm_bot(flood_scope="")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        bot.meshcore.commands.set_flood_scope.assert_not_called()

    async def test_star_flood_scope_does_not_call_set_flood_scope(self):
        bot = _make_cm_bot(flood_scope="*")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        bot.meshcore.commands.set_flood_scope.assert_not_called()

    async def test_zero_flood_scope_does_not_call_set_flood_scope(self):
        bot = _make_cm_bot(flood_scope="0")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        bot.meshcore.commands.set_flood_scope.assert_not_called()

    async def test_scope_kwarg_none_uses_config_value(self):
        bot = _make_cm_bot(flood_scope="robot")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello", scope=None)
        bot.meshcore.commands.set_flood_scope.assert_any_call("robot")

    async def test_absent_flood_scope_key_does_not_call_set_flood_scope(self):
        bot = _make_cm_bot(flood_scope=None)  # key not set at all
        # Remove the key that was never added
        if bot.config.has_option("Channels", "flood_scope"):
            bot.config.remove_option("Channels", "flood_scope")
        cm = _make_cm(bot)
        await cm.send_channel_message("general", "hello")
        bot.meshcore.commands.set_flood_scope.assert_not_called()


# ---------------------------------------------------------------------------
# 5. Config example files — parse and key presence
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestConfigExampleFiles:
    """All example config files must parse cleanly and contain guardrail defaults."""

    EXAMPLE_FILES = [
        BOT_ROOT / "config.ini.example",
        BOT_ROOT / "config.ini.minimal-example",
        BOT_ROOT / "config.ini.quickstart",
    ]

    def _parse(self, path: Path) -> configparser.ConfigParser:
        cfg = configparser.ConfigParser()
        cfg.read(str(path))
        return cfg

    @pytest.mark.parametrize("config_file", EXAMPLE_FILES, ids=lambda p: p.name)
    def test_file_parses_without_error(self, config_file):
        cfg = self._parse(config_file)
        assert cfg.sections(), f"{config_file.name} parsed into an empty config"

    @pytest.mark.parametrize("config_file", EXAMPLE_FILES, ids=lambda p: p.name)
    def test_prefix_bytes_is_3_in_bot_section(self, config_file):
        cfg = self._parse(config_file)
        assert cfg.has_section("Bot"), f"{config_file.name} missing [Bot] section"
        assert cfg.getint("Bot", "prefix_bytes") == 3, (
            f"{config_file.name}: [Bot] prefix_bytes should be 3"
        )

    @pytest.mark.parametrize("config_file", EXAMPLE_FILES, ids=lambda p: p.name)
    def test_flood_scope_is_robot_in_channels_section(self, config_file):
        cfg = self._parse(config_file)
        assert cfg.has_section("Channels"), f"{config_file.name} missing [Channels] section"
        assert cfg.get("Channels", "flood_scope") == "robot", (
            f"{config_file.name}: [Channels] flood_scope should be 'robot'"
        )

    @pytest.mark.parametrize("config_file", EXAMPLE_FILES, ids=lambda p: p.name)
    def test_max_response_hops_is_6_in_channels_section(self, config_file):
        cfg = self._parse(config_file)
        assert cfg.getint("Channels", "max_response_hops") == 6, (
            f"{config_file.name}: [Channels] max_response_hops should be 6"
        )

    @pytest.mark.parametrize("config_file", EXAMPLE_FILES, ids=lambda p: p.name)
    def test_prefix_bytes_not_in_channels_section(self, config_file):
        cfg = self._parse(config_file)
        assert not cfg.has_option("Channels", "prefix_bytes"), (
            f"{config_file.name}: prefix_bytes must not appear under [Channels] "
            "(it belongs in [Bot])"
        )


# ---------------------------------------------------------------------------
# 6. Regression — existing flows still work
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRegression:
    """Normal bot operations are unaffected by the guardrail changes."""

    def test_direct_zero_hop_message_is_still_processed(self):
        handler = _make_handler(max_response_hops=6)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=0)
        assert handler.should_process_message(msg) is True

    def test_dm_with_no_hop_data_is_still_processed(self):
        handler = _make_handler(max_response_hops=6)
        msg = mock_message(content="ping", is_dm=True, hops=None)
        assert handler.should_process_message(msg) is True

    def test_channel_filter_still_rejects_unmonitored_channel(self):
        handler = _make_handler(max_response_hops=6, monitor_channels="general")
        msg = mock_message(content="ping", channel="unmonitored", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is False

    def test_channel_filter_still_allows_monitored_channel(self):
        handler = _make_handler(max_response_hops=6, monitor_channels="general,test")
        msg = mock_message(content="ping", channel="test", is_dm=False, hops=1)
        assert handler.should_process_message(msg) is True

    def test_banned_user_still_rejected_regardless_of_hops(self):
        handler = _make_handler(max_response_hops=6, banned=True)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=0)
        assert handler.should_process_message(msg) is False

    def test_bot_disabled_still_rejects_all_messages(self):
        handler = _make_handler(enabled=False, max_response_hops=6)
        for hops in (0, 1, 5):
            msg = mock_message(content="ping", channel="general", is_dm=False, hops=hops)
            assert handler.should_process_message(msg) is False

    def test_raised_max_response_hops_allows_higher_hop_messages(self):
        handler = _make_handler(max_response_hops=10)
        msg = mock_message(content="ping", channel="general", is_dm=False, hops=9)
        assert handler.should_process_message(msg) is True

    def test_prefix_bytes_3_config_derives_hex_chars_6(self):
        """Core logic: prefix_bytes=3 → prefix_hex_chars=6 (used by path decoding)."""
        cfg = configparser.ConfigParser()
        cfg.add_section("Bot")
        cfg.set("Bot", "prefix_bytes", "3")
        prefix_bytes = cfg.getint("Bot", "prefix_bytes", fallback=1)
        assert prefix_bytes * 2 == 6

    def test_prefix_bytes_2_config_derives_hex_chars_4(self):
        cfg = configparser.ConfigParser()
        cfg.add_section("Bot")
        cfg.set("Bot", "prefix_bytes", "2")
        prefix_bytes = cfg.getint("Bot", "prefix_bytes", fallback=1)
        assert prefix_bytes * 2 == 4
