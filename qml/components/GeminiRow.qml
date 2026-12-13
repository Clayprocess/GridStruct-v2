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
    readonly property real inset: width < 2 * g.comboMin ? g.medium : g.inset
    readonly property real available: width - 2 * inset
    readonly property bool vertical: stacked || actions.implicitWidth + label.implicitWidth + g.large > available
    implicitHeight: Math.max(g.rowHeight, (vertical
        ? copy.height + (actions.height ? g.medium + actions.height : 0)
        : Math.max(copy.height, actions.height)) + g.rowPadding * 2)

    Rectangle {
        visible: row.y > 0
        x: row.inset
        width: row.available
        height: 1
        color: g.line
    }
    Column {
        id: copy
        x: row.inset
        y: row.vertical ? g.rowPadding : Math.round((parent.height - height) / 2)
        width: row.vertical ? row.available : row.available - actions.implicitWidth - g.large
        spacing: g.tiny
        GeminiText { id: label; text: row.title; width: parent.width }
        GeminiText {
            text: row.hint
            visible: text.length > 0
            note: true
            width: parent.width
        }
    }
    Flow {
        id: actions
        // 换行后 implicitWidth 是最宽一行，用它反推自身宽度会让窗口拉宽后仍保持换行。
        width: row.available
        spacing: g.small
        x: row.vertical ? row.inset : parent.width - implicitWidth - row.inset
        // 双行说明向下展开，开关和点击热区仍与首行标题对齐。
        y: row.vertical ? copy.y + copy.height + g.medium
            : height === g.switchHeight && copy.height > height ? g.rowPadding - g.ring
            : Math.round((row.height - height) / 2)
    }
}
