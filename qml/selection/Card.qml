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
    property bool pointerHeld
    readonly property bool actionHeld: pointerHeld || direction.popup.visible
    property bool missing
    property bool truncated
    property string status
    property var entry: null
    property bool sentenceMode
    readonly property bool defining: !!entry && !sentenceMode
    readonly property string result: defining ? entry.result : output.text
    readonly property string copyValue: defining && entry.copyValue ? entry.copyValue : result
    readonly property string selected: output.selectedText
    signal changeDirection(int index)
    signal restoreDefinition()
    signal stopRequested()
    signal copyRequested()
    signal dismissRequested()
    signal dragStarted(int edges, point position)
    signal dragged(point position)
    signal dragEnded()
    signal openSettings()

    // 先按目标宽度排版，避免窗口变宽过程中每少换一行又重启动画。
    property int widthLimit
    // 按最长自然段约两行估宽，逐行清单只增高，不为短行撑出大片空白。
    readonly property int textInset: g.inset + g.small + g.medium
    readonly property int preferredWidth: Math.min(widthLimit, Math.max(404,
        Math.ceil(output.implicitWidth / (2 * g.control)) * g.control + textInset))
    readonly property int preferredHeight: defining
        ? Math.ceil(scroll.y + definitions.height + g.large + actions.height + g.large)
        : Math.ceil(scroll.y + measure.contentHeight + g.small + footer.height + g.inset)
    Text {
        id: measure
        visible: false
        width: root.preferredWidth - root.textInset
        text: output.text
        font: output.font
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    function resetCard() {
        entry = null
        pointerHeld = false
        showDefinition()
    }
    function showDefinition() {
        sentenceMode = false
        missing = false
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
    function sweep(phase, opacity) {
        waitLabel.phase = phase
        waitLabel.opacity = opacity
    }
    function showText(text) {
        if (text.startsWith(output.text)) appendChunk(text.slice(output.length))
        else finishOutput(text)
    }
    function updateOutput(text, append) {
        const follow = scroll.atYEnd && !pointerHeld && !output.selectedText
        const top = scroll.contentY
        // selectionStart 总是较小的下标，反向拖选时必须保留另一端作为起点。
        const cursor = output.cursorPosition
        const anchor = cursor === output.selectionStart ? output.selectionEnd : output.selectionStart
        if (append) output.insert(output.length, text)
        else output.text = text
        if ((pointerHeld || anchor !== cursor) && Math.max(anchor, cursor) <= output.length)
            output.select(anchor, cursor)
        const bottom = Math.max(0, scroll.contentHeight - scroll.height)
        scroll.contentY = follow ? bottom : Math.min(top, bottom)
    }
    function appendChunk(chunk) {
        updateOutput(chunk, true)
    }
    function finishOutput(text) {
        if (text !== output.text) updateOutput(text, false)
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
    component Grip: MouseArea {
        property int edges: 0
        onPressed: mouse => root.dragStarted(edges, mapToGlobal(mouse.x, mouse.y))
        onPositionChanged: mouse => {
            if (pressed) root.dragged(mapToGlobal(mouse.x, mouse.y))
        }
        onReleased: root.dragEnded()
        onCanceled: root.dragEnded()
    }
    Grip {
        width: parent.width
        height: root.defining ? heading.y + heading.height : g.control + 2 * g.medium
        cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
    }
    Column {
        id: heading
        visible: root.defining
        x: g.inset
        y: g.large
        width: root.width - x - g.control - g.inset
        spacing: g.tiny
        GeminiText {
            objectName: "headword"
            width: parent.width
            font.pixelSize: g.titleSize + g.tiny
            font.weight: Font.DemiBold
            text: root.defining ? root.entry.word : ""
        }
        GeminiText {
            objectName: "phonetic"
            width: parent.width
            note: true
            font.pixelSize: g.bodySize
            visible: !!text
            text: {
                if (!root.defining) return ""
                const entry = root.entry
                const base = entry.word.toLowerCase() === entry.headword ? "" : "原形 " + entry.headword
                return [base, entry.phonetic ? "/" + entry.phonetic + "/" : ""].filter(Boolean).join("   ")
            }
        }
    }
    GeminiPillCombo {
        id: direction
        objectName: "direction"
        Accessible.name: "翻译方向"
        visible: !root.defining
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
            objectName: "backToDictionary"
            glyph: "chevron-left"
            text: "返回词典"
            visible: !!root.entry && root.sentenceMode
            onClicked: root.restoreDefinition()
        }
        IconButton {
            objectName: "stop"
            glyph: "stop"
            text: "停止翻译"
            visible: root.running
            onClicked: root.stopRequested()
        }
        IconButton {
            objectName: "copy"
            visible: !root.defining
            ToolTip.text: "复制译文 (Ctrl+C)"
            text: copied.running ? "已复制" : "复制译文"
            glyph: copied.running ? "check" : "copy"
            enabled: root.result.length > 0
            onClicked: { root.copyRequested(); copied.restart() }
        }
        IconButton {
            objectName: "close"
            text: root.defining ? "关闭词典" : "关闭译文"
            ToolTip.text: text + " (Esc)"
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
            top: root.defining ? heading.bottom : direction.bottom
            topMargin: g.large
            bottom: root.defining ? actions.top : footer.top
            bottomMargin: root.defining ? g.large : g.small
        }
        clip: true
        contentHeight: root.defining ? definitions.height : output.height
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar {
            visible: scroll.contentHeight > scroll.height
            background: null
            contentItem: Rectangle { implicitWidth: g.tiny; radius: g.tiny; color: g.off }
        }
        Row {
            id: waitLabel
            objectName: "waitLabel"
            property real phase
            readonly property string message: root.running && root.status ? root.status : "正在翻译…"
            opacity: 0
            visible: root.running && !root.result && opacity > 0
            Repeater {
                model: waitLabel.message.split("")
                delegate: GeminiText {
                    required property int index
                    required property string modelData
                    text: modelData
                    font: output.font
                    opacity: 0.45 + 0.5 * Math.max(0, 1 - Math.abs(index + 2.5 - waitLabel.phase * (waitLabel.message.length + 4)) / 2)
                }
            }
        }
        TextEdit {
            id: output
            visible: !root.defining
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
        Column {
            id: definitions
            width: scroll.width - g.medium
            spacing: g.medium
            visible: root.defining
            Repeater {
                model: root.defining ? root.entry.senses : []
                delegate: Item {
                    id: sense
                    required property var modelData
                    width: definitions.width
                    height: Math.max(tag.height, meaning.height)
                    Rectangle {
                        id: tag
                        width: g.switchWidth
                        height: g.iconSize + g.tiny
                        radius: g.iconGap
                        color: g.pill
                        visible: !!sense.modelData[0]
                        GeminiText {
                            anchors.centerIn: parent
                            font.pixelSize: g.noteSize
                            text: sense.modelData[0]
                        }
                    }
                    GeminiText {
                        id: meaning
                        x: tag.visible ? tag.width + g.medium : 0
                        width: parent.width - x
                        lineHeightMode: Text.FixedHeight
                        lineHeight: tag.height
                        text: sense.modelData[1]
                        MouseArea {
                            objectName: "conversion"
                            anchors.fill: parent
                            enabled: root.defining && !!root.entry.copyValue
                            cursorShape: Qt.PointingHandCursor
                            onClicked: { root.copyRequested(); copied.restart() }
                        }
                    }
                }
            }
            Rectangle {
                width: parent.width
                height: 1
                visible: forms.visible
                color: g.line
            }
            Flow {
                id: forms
                objectName: "forms"
                width: parent.width
                visible: root.defining && root.entry.forms.length > 0
                spacing: g.medium
                Repeater {
                    model: root.defining ? root.entry.forms : []
                    delegate: GeminiText {
                        required property string modelData
                        note: true
                        text: modelData
                        width: Math.min(implicitWidth, forms.width)
                    }
                }
            }
        }
    }
    Row {
        id: actions
        visible: root.defining
        anchors { right: parent.right; bottom: parent.bottom; margins: g.large }
        spacing: g.small
        GeminiPillButton {
            objectName: "sentence"
            text: "整句翻译"
            glyph: "languages"
            onClicked: root.changeDirection(0)
        }
        GeminiPillButton {
            objectName: "copyDefinition"
            primary: true
            width: Math.max(implicitWidth, g.buttonMin + g.tiny)
            text: copied.running ? "已复制" : root.entry && root.entry.copyValue ? "复制数值" : "复制释义"
            onClicked: { root.copyRequested(); copied.restart() }
        }
    }
    GeminiText {
        anchors.centerIn: scroll
        width: scroll.width - g.medium
        horizontalAlignment: Text.AlignHCenter
        color: g.note
        visible: !root.running && !root.defining && !root.missing && !root.result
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
    Repeater {
        model: [Qt.LeftEdge, Qt.RightEdge, Qt.TopEdge, Qt.BottomEdge,
                Qt.TopEdge | Qt.LeftEdge, Qt.BottomEdge | Qt.RightEdge,
                Qt.TopEdge | Qt.RightEdge, Qt.BottomEdge | Qt.LeftEdge]
        delegate: Grip {
            required property int modelData
            edges: modelData
            readonly property bool horizontal: edges & (Qt.LeftEdge | Qt.RightEdge)
            readonly property bool vertical: edges & (Qt.TopEdge | Qt.BottomEdge)
            readonly property int thickness: horizontal && vertical ? g.medium : g.tiny
            width: horizontal ? thickness : root.width
            height: vertical ? thickness : root.height
            x: edges & Qt.RightEdge ? root.width - width : 0
            y: edges & Qt.BottomEdge ? root.height - height : 0
            cursorShape: !horizontal ? Qt.SizeVerCursor : !vertical ? Qt.SizeHorCursor
                : (edges === (Qt.TopEdge | Qt.LeftEdge) || edges === (Qt.BottomEdge | Qt.RightEdge))
                  ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
        }
    }
}
