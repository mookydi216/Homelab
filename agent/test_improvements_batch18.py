"""Tests for the eighteenth batch of TestMode-only improvements. Run: python test_improvements_batch18.py"""
from __future__ import annotations

import assistant
import localai
import mqtt_client
import stt


# --------------------------------------------------------------------------- assistant
def test_assistant_by_words_and_answer_lines():
    assert assistant.by_word("rules") == "quick command"
    assert assistant.by_word("pc") == "the big PC"
    assert assistant.by_word("this server") == "this server"
    assert assistant.by_word("") == "unknown"
    line = assistant.answer_line({"reply": "OK, turning on the lamp.", "by": "rules"})
    assert "OK, turning on the lamp." in line and "quick command" in line
    err = assistant.answer_line({"reply": "No.", "by": "rules", "error": "timeout"})
    assert "error: timeout" in err


def test_assistant_actions_and_summary():
    assert assistant.action_word({"scene": "Movie"}) == "scene Movie"
    assert assistant.action_word({"devices": ["a", "b"], "on": True}) == "turn everything on"
    assert assistant.action_word({"devices": ["a"], "bri": 50}) == "set a light brightness 50"
    assert assistant.action_word({"devices": ["a"], "relative": "up"}) == "make a light up"
    assert assistant.action_word({}) == "did something"
    assert assistant.actions_text([{"scene": "Movie"}, {"devices": ["a"], "on": False}]) == "scene Movie; turn a light off"
    assert assistant.actions_text([]) == "nothing to do"
    s = assistant.assistant_summary([{"by": "rules"}, {"by": "rules"}, {"by": "pc"}])
    assert s == {"total": 3, "rules": 2, "ai": 1, "text": "2 quick, 1 by AI"}


# --------------------------------------------------------------------------- localai
def test_localai_where_latency_chat_lines():
    assert localai.where_word("this server") == "this server"
    assert localai.where_word("local") == "this server"
    assert localai.where_word("Big PC") == "Big PC"
    assert localai.where_word("") == "unknown"
    assert localai.latency_text(340) == "340 ms"
    assert localai.latency_text(2400) == "2.4 s"
    line = localai.chat_line({"text": "Hello there friend", "where": "pc", "ms": 250})
    assert "Hello there friend" in line and "pc" in line and "250 ms" in line
    assert "no answer" in localai.chat_line({})


def test_localai_places_and_model_labels():
    places = [("Big PC", {}), ("this server", {})]
    assert localai.places_line(places) == "Big PC → this server"
    assert localai.places_line([]) == "no AI available"
    assert localai.model_label("qwen3:14b") == "qwen3:14b"
    assert localai.model_label("llama3.2:3b:latest") == "llama3.2:3b"
    assert localai.model_label("") == "automatic"


# --------------------------------------------------------------------------- stt
def test_stt_language_transcript_lines():
    assert stt.language_word("en") == "English"
    assert stt.language_word("pt-BR") == "Portuguese (Brazil)"
    assert stt.language_word("zz") == "ZZ"
    assert stt.language_word("") == "automatic"
    assert "hello world" in stt.transcript_line({"text": "hello world", "where": "pc"})
    assert "nothing recognised" in stt.transcript_line({})


def test_stt_wav_length_setup():
    assert stt.wav_seconds(44) == 0
    assert stt.wav_seconds(44 + 32000) == 1
    assert stt.wav_seconds(44 + 32000 * 65) == 65
    assert stt.length_text(95) == "1:35"
    assert stt.length_text(5) == "0:05"
    assert "local command" in stt.setup_hint({"command": "whisper-cli -f {wav}"})
    assert "transcription server" in stt.setup_hint({})


# --------------------------------------------------------------------------- mqtt_client
def test_mqtt_connection_topic_helpers():
    assert mqtt_client.broker_line("localhost") == "mqtt://localhost:1883"
    assert mqtt_client.broker_line("broker.local", 8883, tls=True) == "mqtts://broker.local:8883"
    assert mqtt_client.topic_levels("stat/desk/POWER") == 3
    assert mqtt_client.topic_levels("/stat/desk/POWER/") == 3
    assert mqtt_client.topic_levels("") == 0
    assert mqtt_client.topic_word("stat/desk-lamp/POWER") == "power"
    assert mqtt_client.topic_word("") == "?"
    assert mqtt_client.connection_word(True) == "connected"
    assert mqtt_client.connection_word(False, "refused") == "disconnected (refused)"
    assert mqtt_client.connection_word(False) == "disconnected"


def test_mqtt_feed_summary():
    s = mqtt_client.feed_summary({"a": "1", "b": "0"})
    assert s == {"topics": 2, "text": "2 live topics"}
    assert mqtt_client.feed_summary({"a": "1"})["text"] == "1 live topic"
    assert mqtt_client.feed_summary({})["text"] == "no live topics"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
