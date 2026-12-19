"""L4 只接受账号已选中的设备。"""

from types import SimpleNamespace

import pytest
from maafw_interface.host.device_state import bound_game


def binding(game_id, device_id="-", reason=""):
    return SimpleNamespace(
        game=SimpleNamespace(
            game_id=game_id, device_id=device_id, unavailable_reason=reason
        )
    )


def test_explicit_native_and_inheritance():
    script = binding("game", "device")
    game = SimpleNamespace(uid="game")
    handle = SimpleNamespace(control=SimpleNamespace(config=game), device_uid="device")
    assert bound_game(script, binding("-"), None) is None
    assert bound_game(script, binding("@parent"), handle) is game
    assert bound_game(binding("-"), script, handle) is game
    with pytest.raises(ValueError, match="未选择"):
        bound_game(script, binding("-"), handle)
    for selection in (binding("other", "device"), binding("game", "other")):
        with pytest.raises(ValueError, match="不一致"):
            bound_game(script, selection, handle)


@pytest.mark.parametrize(
    ("script", "account", "message"),
    [
        (binding("-"), binding("-", reason="旧设备不存在"), "旧设备不存在"),
        (binding("-", reason="托管失效"), binding("@parent"), "托管失效"),
        (binding("-"), binding("@parent"), "未选择"),
        (binding("game", "device"), binding("@parent"), "不完整"),
        (binding("-"), binding("game"), "不完整"),
        (binding("-"), binding("game", "device"), "不完整"),
    ],
)
def test_lost_binding_never_falls_back_to_native(script, account, message):
    with pytest.raises(ValueError, match=message):
        bound_game(script, account, None)
