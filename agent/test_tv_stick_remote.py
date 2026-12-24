"""TV stick: remote keys get player meanings (2026-11-30)."""
import tv_stick


def test_remote_keys_map_to_player_commands():
    assert tv_stick.remote_command("MoveRight", 100) == ("seek", 110)
    assert tv_stick.remote_command("MoveLeft", 5) == ("seek", 0.0)
    assert tv_stick.remote_command("MoveUp", None) == ("volumeup", None)
    assert tv_stick.remote_command("Select", None) == ("playpause", None)
    assert tv_stick.remote_command("Back", None) == ("stop", None)
    assert tv_stick.remote_command("Pause", None) == ("pause", None)
