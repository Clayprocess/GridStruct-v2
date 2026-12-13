import QtQuick
import "../components"

GeminiPillButton {
    signal cancelled()
    property string original
    property string unavailable
    onActiveFocusChanged: if (activeFocus) original = sequence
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
        sequence = original
        cancelled()
    }
    Keys.onPressed: event => {
        if ([Qt.Key_Tab, Qt.Key_Backtab].includes(event.key))
            return
        event.accepted = true
        if (![Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta].includes(event.key))
            recorded(event.key, event.modifiers)
    }
    signal recorded(int key, int modifiers)
}
