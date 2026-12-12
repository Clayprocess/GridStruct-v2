import QtQuick

Image {
    required property string name
    property string role: "text"
    width: g.iconSize
    height: width
    sourceSize: Qt.size(width * Screen.devicePixelRatio, height * Screen.devicePixelRatio)
    source: "image://lucide/" + g.mode + "/" + role + "/" + name
}
