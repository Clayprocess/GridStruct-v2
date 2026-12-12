import QtQuick
import QtQuick.Controls.Basic
import "../components"

Item {
    id: root
    signal translate()
    signal faded()

    function reset() {
        fade.stop()
        opacity = 1
    }
    function dismiss() {
        if (!fade.running) fade.start()
    }
    NumberAnimation {
        id: fade
        target: root
        property: "opacity"
        to: 0
        duration: g.duration
        easing.type: Easing.OutCubic
        onFinished: root.faded()
    }
    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: g.shadow
    }
    Button {
        id: action
        anchors.fill: parent
        padding: 0
        focusPolicy: Qt.NoFocus
        hoverEnabled: true
        Accessible.name: "翻译选中文字"
        onClicked: root.translate()
        background: Rectangle {
            anchors.fill: parent
            anchors.margins: 1
            anchors.topMargin: 0.5
            anchors.bottomMargin: 1.5
            radius: height / 2
            color: action.down ? g.selected : action.hovered ? g.hover
                : g.mode === "dark" ? g.card : g.canvas
            Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        }
        contentItem: Item {
            GeminiIcon { anchors.centerIn: parent; name: "languages" }
        }
    }
}
