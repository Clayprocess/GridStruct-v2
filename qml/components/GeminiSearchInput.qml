import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field
    placeholderText: "搜索"
    Accessible.name: "搜索设置"
    color: g.text
    placeholderTextColor: g.note
    font.pixelSize: g.bodySize
    implicitHeight: g.control
    leftPadding: g.control + g.tiny
    rightPadding: g.control
    background: Rectangle { color: g.search; radius: height / 2 }
    GeminiIcon {
        x: g.medium
        anchors.verticalCenter: parent.verticalCenter
        name: "search"
        role: "note"
    }
    Button {
        visible: field.text.length > 0
        anchors.right: parent.right
        width: g.control
        height: width
        padding: g.small
        focusPolicy: Qt.NoFocus
        Accessible.name: "清空搜索"
        contentItem: GeminiIcon { name: "x"; role: "note" }
        background: null
        onClicked: { field.clear(); field.forceActiveFocus() }
    }
    GeminiFocus { visible: field.activeFocus }
}
