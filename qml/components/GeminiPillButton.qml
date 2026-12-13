import QtQuick
import QtQuick.Controls.Basic

Button {
    id: button
    property bool primary: false
    property string glyph
    implicitWidth: Math.max(g.buttonMin, label.implicitWidth + g.buttonPadding * 2)
    implicitHeight: g.control
    padding: 0
    opacity: enabled ? 1 : 0.48
    hoverEnabled: true
    Keys.onReturnPressed: clicked()
    Keys.onEnterPressed: clicked()
    contentItem: GeminiText {
        id: label
        font.pixelSize: g.buttonSize
        leftPadding: button.glyph ? g.iconSize + g.iconGap : 0
        Loader {
            active: !!button.glyph
            anchors.verticalCenter: parent.verticalCenter
            anchors.left: parent.left
            anchors.leftMargin: (parent.width - label.implicitWidth) / 2
            sourceComponent: GeminiIcon { name: button.glyph }
        }
        horizontalAlignment: Text.AlignHCenter
        text: button.text
        color: button.primary ? g.white : g.text
    }
    background: Rectangle {
        radius: height / 2
        // 只过渡交互状态，让底色和文字在切主题的同一帧更新。
        property real highlight: button.down || button.hovered ? 1 : 0
        color: button.primary ? g.copy : Qt.tint(g.pill, Qt.alpha(g.selected, highlight))
        opacity: button.down ? 0.7 : button.primary && button.hovered ? 0.88 : 1
        Behavior on highlight { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        Behavior on opacity { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
    }
    GeminiFocus {}
}
