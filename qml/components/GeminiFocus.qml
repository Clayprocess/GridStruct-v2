import QtQuick

Rectangle {
    anchors.fill: parent
    anchors.margins: -2 * g.ring
    radius: height / 2
    color: g.clear
    border.color: g.accent
    border.width: g.ring
    visible: parent.visualFocus
}
