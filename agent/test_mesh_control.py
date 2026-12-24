from mesh_control import MAX_QUEUED, MeshControl


def test_queue_send_and_drain_once():
    mc = MeshControl()
    id1 = mc.queue_send("p:all", "hello")
    id2 = mc.queue_send("p:dm:7", "on my way")
    assert id2 == id1 + 1
    sends = mc.drain()
    assert [s["conv"] for s in sends] == ["p:all", "p:dm:7"]
    assert [s["text"] for s in sends] == ["hello", "on my way"]
    assert mc.drain() == []  # drained once, nothing left


def test_rejects_blank_conv_or_text():
    mc = MeshControl()
    for conv, text in (("", "hi"), ("p:all", ""), ("p:all", "   ")):
        try:
            mc.queue_send(conv, text)
            raised = False
        except ValueError:
            raised = True
        assert raised


def test_long_text_is_truncated_not_rejected():
    mc = MeshControl()
    mc.queue_send("p:all", "x" * 500)
    assert len(mc.drain()[0]["text"]) == 200


def test_queue_drops_oldest_past_the_cap():
    mc = MeshControl()
    for i in range(MAX_QUEUED + 5):
        mc.queue_send("p:all", f"msg {i}")
    sends = mc.drain()
    assert len(sends) == MAX_QUEUED
    assert sends[0]["text"] == f"msg {5}"  # the 5 oldest were dropped to stay at the cap
    assert sends[-1]["text"] == f"msg {MAX_QUEUED + 4}"
