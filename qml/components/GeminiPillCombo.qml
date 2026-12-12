import QtQuick
import QtQuick.Controls.Basic

ComboBox {
    id: control
    property var values: model
    function findData(value) { return values.indexOf(value) }
    function setCurrentIndex(index) { currentIndex = Math.max(0, index) }
    function currentData() { return values[currentIndex] }
    implicitWidth: Math.max(g.comboMin, label.implicitWidth + leftPadding + rightPadding)
    implicitHeight: g.control
    padding: 0
    leftPadding: g.large
    rightPadding: g.control + g.tiny
    hoverEnabled: true
    background: Rectangle {
        radius: height / 2
        border.color: g.comboBorder
        color: control.hovered || control.down ? g.selected : g.pill
        Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
    }
    indicator: GeminiIcon {
        name: "chevron-down"
        x: control.width - width - g.medium
        anchors.verticalCenter: parent.verticalCenter
    }
    contentItem: GeminiText {
        id: label
        text: control.displayText
        horizontalAlignment: Text.AlignHCenter
    }
    delegate: ItemDelegate {
        required property int index
        width: ListView.view.width
        height: g.navHeight
        highlighted: control.highlightedIndex === index
        contentItem: GeminiText {
            text: control.textAt(index)
            horizontalAlignment: Text.AlignHCenter
            font.weight: control.currentIndex === index ? Font.DemiBold : Font.Normal
        }
        background: Rectangle {
            radius: g.navRadius
            color: parent.highlighted ? g.selected : g.card
        }
    }
    popup: Popup {
        y: control.height + g.tiny
        width: control.width
        padding: g.tiny
        margins: g.small
        background: Rectangle { color: g.card; radius: g.cardRadius; border.color: g.line }
        contentItem: ListView {
            implicitHeight: contentHeight
            model: control.delegateModel
            currentIndex: control.highlightedIndex
            highlightMoveDuration: 0
            clip: true
        }
    }
    GeminiFocus {}
}
