import QtQuick

Rectangle {
    id: card
    default property alias rows: body.data
    property string query: ""
    property string keywords: ""
    property bool selected: true
    width: parent.width
    implicitHeight: body.implicitHeight
    radius: g.cardRadius
    color: g.card
    border.color: g.line
    visible: body.children.some(row => row.matches)

    Column {
        id: body
        readonly property string filterText: card.query
        readonly property string groupText: card.keywords
        readonly property bool activeGroup: card.selected
        width: parent.width
    }
}
