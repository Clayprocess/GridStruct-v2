import QtQuick
import QtQuick.Controls.Basic

Switch {
    id: control
    implicitWidth: g.switchWidth
    implicitHeight: g.switchHeight
    padding: 0
    opacity: enabled ? 1 : 0.48
    function isChecked() { return checked }
    function setChecked(value) { checked = value }
    contentItem: null
    indicator: Rectangle {
        width: control.width
        height: control.height
        radius: height / 2
        color: control.checked ? g.accent : g.off
        Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        Rectangle {
            width: g.thumb
            height: width
            radius: width / 2
            color: g.white
            y: (parent.height - height) / 2
            x: y + (parent.width - width - 2 * y) * control.visualPosition
            Behavior on x {
                enabled: !control.down
                NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic }
            }
            Rectangle {
                z: -1
                y: 1
                width: parent.width
                height: width
                radius: width / 2
                color: g.shadow
            }
        }
    }
    GeminiFocus {}
}
