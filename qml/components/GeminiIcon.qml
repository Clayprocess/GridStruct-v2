import QtQuick

Image {
    required property string name
    property string role: "text"
    width: g.iconSize
    height: width
    // Qt Quick 在请求 provider 时按窗口 DPR 换算为物理像素，切屏后自动重算。
    sourceSize: Qt.size(width, height)
    source: "image://icons/" + g.mode + "/" + role + "/" + name
}
