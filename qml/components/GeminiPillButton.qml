import QtQuick
import QtQuick.Controls.Basic

Button {
    id: button
    property bool primary: false
    implicitWidth: Math.max(g.buttonMin, label.implicitWidth + g.large * 2)
    implicitHeight: g.control
    padding: 0
    opacity: enabled ? 1 : 0.48
    hoverEnabled: true
    Keys.onReturnPressed: clicked()
    Keys.onEnterPressed: clicked()
    contentItem: GeminiText {
        id: label
        horizontalAlignment: Text.AlignHCenter
        text: button.text
        color: button.primary ? g.white : g.text
    }
    background: Rectangle {
        radius: height / 2
        color: button.primary ? g.accent : button.down || button.hovered ? g.selected : g.pill
        opacity: button.down ? 0.7 : button.primary && button.hovered ? 0.88 : 1
        Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        Behavior on opacity { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
    }
    GeminiFocus {}
}
