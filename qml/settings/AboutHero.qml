pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "../components"

Item {
    id: hero
    required property string version
    required property string query
    required property bool selected
    required property string keywords
    required property bool inViewport
    readonly property bool showingAbout: selected && !query
    readonly property bool active: showingAbout && visible && inViewport && g.duration > 0
        && !!hostWindow && hostWindow.active && hostWindow.visible && hostWindow.visibility !== Window.Minimized
    readonly property bool narrow: width < 3 * g.comboMin + g.medium
    readonly property real inset: width < 2 * g.comboMin ? g.medium : g.inset
    property real introProgress: 1
    property real sweepProgress: -1

    visible: query ? keywords.toLowerCase().includes(query) : selected
    width: parent.width
    implicitHeight: content.implicitHeight + 2 * content.y

    // 从托盘直达时先选页再显示窗口。失焦后回到同一页只恢复雾光。
    property bool entering: false
    onShowingAboutChanged: {
        entering = showingAbout && g.duration > 0
        if (active && entering)
            intro.restart()
    }
    onActiveChanged: {
        if (active) {
            if (entering)
                intro.restart()
        } else {
            intro.stop()
            sweep.stop()
            introProgress = 1
            sweepProgress = -1
        }
    }

    NumberAnimation {
        id: intro
        target: hero
        property: "introProgress"
        from: 0
        to: 1
        duration: Math.round(g.duration * 4.8)
        onStarted: hero.entering = false
    }
    NumberAnimation {
        id: sweep
        target: hero
        property: "sweepProgress"
        from: -0.25
        to: 1.25
        duration: g.duration * 3
        onFinished: hero.sweepProgress = -1
    }

    AboutMist {
        anchors.fill: parent
        running: hero.active
    }

    Flow {
        id: content
        x: hero.inset
        y: g.margin
        width: parent.width - 2 * x
        spacing: hero.narrow ? g.medium : g.margin

        Item {
            width: logo.width
            height: hero.narrow ? logo.height : Math.max(logo.height, copy.implicitHeight)

            Item {
                id: logo
                objectName: "aboutIcon"
                width: hero.narrow ? g.header : Math.min(g.header + g.margin, content.width - content.spacing - 2 * g.comboMin)
                height: width
                anchors.verticalCenter: parent.verticalCenter
                // 将 SVG 左侧内留白扣掉，让第一块的实边与卡片文字对齐。
                x: -16 * unit
                readonly property real unit: width / 256

                Repeater {
                    // assets/app/gridstruct.svg 的 256 坐标系，每行只保留原图已有的格子。
                    model: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 13]
                    delegate: Rectangle {
                        required property int modelData
                        readonly property int row: Math.floor(modelData / 4)
                        readonly property int col: modelData % 4
                        readonly property int diagonal: row + col
                        readonly property real order: (diagonal + row * 0.16) / 4.48
                        // 共享线性时钟，每块从自己的起点按 OutCubic 曲线浮现。
                        readonly property real time: Math.max(0, Math.min(1, (hero.introProgress - order * 0.68) / 0.32))
                        readonly property real remaining: Math.pow(1 - time, 3)
                        readonly property real distance: Math.abs(hero.sweepProgress - order)
                        readonly property real glint: distance < 0.25 ? (1 + Math.cos(4 * Math.PI * distance)) / 2 : 0
                        width: (diagonal <= 2 ? 48 : diagonal === 3 ? 40 : 32) * logo.unit
                        height: width
                        radius: width * 0.3
                        x: (40 + 60 * col) * logo.unit - width / 2
                        y: (40 + 60 * row) * logo.unit - height / 2 + remaining * g.medium / 4
                        opacity: 1 - remaining
                        scale: 1 - 0.14 * remaining
                        color: Qt.tint(g.text, Qt.alpha(g.note, 0.38 * glint))
                        antialiasing: true
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onEntered: if (hero.active && !intro.running) sweep.restart()
                    onClicked: if (hero.active && !intro.running) sweep.restart()
                }
            }
        }

        Column {
            id: copy
            width: hero.narrow ? parent.width : parent.width - logo.width - parent.spacing
            spacing: g.small

            GeminiText {
                width: parent.width
                text: "GridStruct-V2"
                font.pixelSize: hero.narrow ? g.titleSize + g.tiny : g.titleSize + g.small
                font.weight: Font.DemiBold
            }

            Flow {
                width: parent.width
                spacing: g.tiny

                Rectangle {
                    height: Math.max(g.control - g.tiny, versionLabel.contentHeight + 2 * g.tiny)
                    width: Math.min(parent.width, versionLabel.implicitWidth + 2 * g.medium)
                    radius: height / 2
                    color: Qt.alpha(g.card, 0.78)
                    border.width: g.ring / 2
                    border.color: Qt.alpha(g.text, 0.09)
                    GeminiText {
                        id: versionLabel
                        objectName: "identityVersion"
                        anchors.centerIn: parent
                        width: parent.width - 2 * g.tiny
                        height: parent.height
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: g.noteSize - 1
                        text: "v" + hero.version + " · Windows 便携版"
                        note: true
                        font.weight: Font.Medium
                    }
                }

                AbstractButton {
                    id: copyVersion
                    objectName: "copyVersion"
                    width: g.control - g.tiny
                    height: width
                    hoverEnabled: true
                    Accessible.name: "复制版本号"
                    ToolTip.visible: hovered
                    ToolTip.text: "复制版本号"
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                    background: Rectangle {
                        radius: height / 2
                        color: copyVersion.down ? g.selected : g.hover
                        opacity: copyVersion.hovered || copyVersion.down ? 1 : 0
                        Behavior on opacity { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                    }
                    contentItem: Item {
                        GeminiIcon {
                            anchors.centerIn: parent
                            name: "copy"
                            role: copyVersion.hovered ? "text" : "note"
                        }
                    }
                    GeminiFocus {}
                }
            }

            GeminiText {
                width: parent.width
                note: true
                // 光带经过时仍要保持小字与底色的对比度。
                color: Qt.tint(g.note, Qt.alpha(g.text, g.mode === "dark" ? 0.22 : 0.12))
                text: "截图、文档识别与翻译均在本机离线完成"
            }
        }
    }
}
