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
        property real highlight: control.hovered || control.down ? 1 : 0
        color: Qt.tint(g.pill, Qt.alpha(g.selected, highlight))
        Behavior on highlight { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
    }
    indicator: GeminiIcon {
        name: "chevron-down"
        x: control.width - width - g.medium
        anchors.verticalCenter: parent.verticalCenter
    }
    contentItem: GeminiText {
        id: label
        font.pixelSize: g.buttonSize
        text: control.displayText
        horizontalAlignment: Text.AlignHCenter
    }
    delegate: ItemDelegate {
        required property int index
        width: ListView.view.width
        height: g.control
        padding: 0
        leftPadding: g.medium
        hoverEnabled: true
        highlighted: control.highlightedIndex === index
        contentItem: GeminiText {
            text: control.textAt(index)
            font.pixelSize: g.buttonSize
            horizontalAlignment: Text.AlignLeft
        }
        background: Rectangle {
            radius: g.navRadius
            color: g.mode === "dark" ? g.selected : g.hover
            opacity: parent.highlighted ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        }
    }
    popup: Popup {
        y: control.height + g.tiny
        width: control.width
        padding: g.tiny
        margins: g.small
        background: Item {
            // 软件渲染也能用的分层投影，无需额外的 Qt 特效模块。
            Repeater {
                model: g.small
                Rectangle {
                    required property int index
                    anchors.fill: parent
                    anchors.margins: -index
                    anchors.topMargin: -index + g.tiny
                    anchors.bottomMargin: -index - g.tiny
                    radius: g.cardRadius + index
                    color: g.shadow
                    opacity: (g.small - index) / (g.small * 4)
                }
            }
            Rectangle { anchors.fill: parent; color: g.popup; radius: g.cardRadius }
        }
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
