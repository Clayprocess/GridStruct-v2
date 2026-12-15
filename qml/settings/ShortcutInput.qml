import QtQuick
import "../components"

GeminiPillButton {
    signal cancelled()
    property string unavailable
    property string sequence: ""
    function setKeySequence(value) { sequence = value }
    function clear() { sequence = "" }
    text: sequence && sequence === unavailable ? sequence + "（冲突未生效）" : sequence || "未设置"
    onClicked: forceActiveFocus(Qt.TabFocusReason)
    Keys.onShortcutOverride: event => {
        if (![Qt.Key_Tab, Qt.Key_Backtab].includes(event.key))
            event.accepted = true
    }
    Keys.onEscapePressed: event => {
        event.accepted = true
        cancelled()
    }
    Keys.onPressed: event => {
        if ([Qt.Key_Tab, Qt.Key_Backtab].includes(event.key))
            return
        event.accepted = true
        if (!event.isAutoRepeat && ![Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta].includes(event.key))
            recorded(event.key, event.modifiers)
    }
    signal recorded(int key, int modifiers)
}
