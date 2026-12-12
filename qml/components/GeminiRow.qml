import QtQuick

Item {
    id: row
    required property string title
    property string hint: ""
    property string keywords: ""
    property bool stacked: false
    default property alias controls: actions.data
    readonly property bool matches: parent.filterText
        ? [parent.groupText, title, hint, keywords].join(" ").toLowerCase().includes(parent.filterText)
        : parent.activeGroup
    visible: matches
    width: parent.width
    readonly property real available: width - 2 * g.inset
    readonly property bool vertical: stacked || actions.implicitWidth + label.implicitWidth + g.large > available
    implicitHeight: Math.max(g.rowHeight, (vertical
        ? copy.height + (actions.height ? g.medium + actions.height : 0)
        : Math.max(copy.height, actions.height)) + g.rowPadding * 2)

    Rectangle {
        visible: row.y > 0
        x: g.inset
        width: row.available
        height: 1
        color: g.line
    }
    Column {
        id: copy
        x: g.inset
        y: row.vertical ? g.rowPadding : Math.round((parent.height - height) / 2)
        width: row.vertical ? row.available : row.available - actions.width - g.large
        spacing: g.tiny
        GeminiText { id: label; text: row.title; width: parent.width }
        GeminiText {
            text: row.hint
            visible: text.length > 0
            note: true
            width: parent.width
        }
    }
    Row {
        id: actions
        spacing: g.small
        x: row.vertical ? g.inset : parent.width - width - g.inset
        y: row.vertical ? copy.y + copy.height + g.medium : Math.round((row.height - height) / 2)
    }
}
