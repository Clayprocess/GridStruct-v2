pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "../components"

Rectangle {
    id: root
    radius: g.cardRadius
    color: g.mode === "dark" ? g.card : g.canvas
    border.color: g.mode === "dark" ? g.comboBorder : g.line

    property bool running
    property bool missing
    property bool truncated
    property string status
    readonly property string result: output.text
    readonly property string selected: output.selectedText
    signal changeDirection(int index)
    signal stopRequested()
    signal copyRequested()
    signal dismissRequested()
    signal dragRequested()
    signal openSettings()

    function resetCard() {
        direction.popup.close()
        direction.currentIndex = 0
        clearOutput()
    }
    function clearOutput() {
        copied.stop()
        output.clear()
        scroll.contentY = 0
        status = ""
    }
    function appendChunk(chunk) {
        // 逐段插入，保留阅读时已经拖选的文字。
        const start = output.selectionStart
        const end = output.selectionEnd
        output.insert(output.length, chunk)
        if (start !== end) output.select(start, end)
    }
    function finishOutput(text) {
        if (text === output.text) return
        const start = output.selectionStart
        const end = output.selectionEnd
        output.text = text
        if (start !== end && end <= output.length) output.select(start, end)
    }

    component IconButton: Button {
        id: button
        required property string glyph
        width: g.control
        height: width
        padding: g.small
        opacity: enabled ? 1 : 0.38
        hoverEnabled: true
        Accessible.name: text
        ToolTip.visible: hovered
        ToolTip.text: text
        contentItem: Item {
            GeminiIcon { anchors.centerIn: parent; name: button.glyph }
        }
        background: Rectangle {
            radius: height / 2
            color: button.down ? g.selected : button.hovered ? g.hover : g.clear
            Behavior on color { ColorAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
        }
        GeminiFocus {}
    }
    MouseArea {
        width: parent.width
        height: g.control + 2 * g.medium
        onPressed: root.dragRequested()
    }
    GeminiPillCombo {
        id: direction
        objectName: "direction"
        Accessible.name: "翻译方向"
        x: g.large
        y: g.medium
        model: ["自动检测", "英 → 中", "中 → 英"]
        onActivated: index => root.changeDirection(index)
    }
    Timer { id: copied; interval: 1200 }
    Row {
        anchors.right: parent.right
        anchors.rightMargin: g.medium
        y: direction.y
        spacing: g.tiny
        IconButton {
            objectName: "stop"
            glyph: "stop"
            text: "停止翻译"
            visible: root.running
            onClicked: root.stopRequested()
        }
        IconButton {
            objectName: "copy"
            ToolTip.text: "复制译文 (Ctrl+C)"
            text: copied.running ? "已复制" : "复制译文"
            glyph: copied.running ? "check" : "copy"
            enabled: root.result.length > 0
            onClicked: { root.copyRequested(); copied.restart() }
        }
        IconButton {
            objectName: "close"
            text: "关闭译文"
            ToolTip.text: "关闭译文 (Esc)"
            glyph: "x"
            onClicked: root.dismissRequested()
        }
    }
    Flickable {
        id: scroll
        objectName: "scroll"
        anchors {
            left: parent.left; right: parent.right
            leftMargin: g.inset; rightMargin: g.small
            top: direction.bottom; topMargin: g.large
            bottom: footer.top; bottomMargin: g.small
        }
        clip: true
        contentHeight: output.height
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar {
            visible: scroll.contentHeight > scroll.height
            background: null
            contentItem: Rectangle { implicitWidth: g.tiny; radius: g.tiny; color: g.off }
        }
        TextEdit {
            id: output
            objectName: "output"
            width: scroll.width - g.medium
            height: contentHeight
            readOnly: true
            selectByMouse: true
            persistentSelection: true
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.Wrap
            color: g.text
            selectionColor: g.accent
            selectedTextColor: g.white
            font.pixelSize: g.titleSize
        }
    }
    GeminiText {
        anchors.centerIn: scroll
        width: scroll.width - g.medium
        horizontalAlignment: Text.AlignHCenter
        color: g.note
        visible: !root.missing && !root.result
        text: root.status
    }
    Column {
        visible: root.missing
        anchors.centerIn: scroll
        spacing: g.medium
        GeminiText { text: "安装离线翻译包后，即可在本机翻译选中文字。" }
        GeminiPillButton {
            objectName: "settings"
            anchors.horizontalCenter: parent.horizontalCenter
            text: "前往安装"
            onClicked: root.openSettings()
        }
    }
    GeminiText {
        id: footer
        objectName: "footer"
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: g.inset }
        note: true
        maximumLineCount: 2
        elide: Text.ElideRight
        text: [root.truncated ? "仅翻译部分内容（限 3000 字）" : "", root.missing || root.result ? root.status : ""].filter(Boolean).join("\n")
    }
}
