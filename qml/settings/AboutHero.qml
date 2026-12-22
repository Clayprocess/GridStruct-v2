import QtQuick
import QtQuick.Controls.Basic
import "../components"

Item {
    id: hero
    property string version: ""
    property string query: ""
    property bool selected: false
    property string keywords: ""
    // 主入场进度（0→1）；由 450ms 动画驱动，也可在离屏采样时直接定位关键帧。
    property real introProgress: 1.0
    // 悬停/点击时的对角微光扫过进度，空闲时为 -1，不占用后台渲染。
    property real sweepProgress: -1.0
    property real sweepStrength: 0.09
    readonly property bool matches: query
        ? keywords.toLowerCase().includes(query)
        : selected
    // 离页、窗口隐藏或最小化时立即停表，避免后台空转。
    readonly property bool active: visible && (!Window.window
        || (Window.window.visible
            && Window.window.visibility !== Window.Hidden
            && Window.window.visibility !== Window.Minimized))
    readonly property bool narrow: width < 2 * g.comboMin + g.large * 5
    readonly property real tileSize: narrow ? 56 : 72
    readonly property real gridSize: narrow ? 36 : 48
    readonly property real cellGap: gridSize * 0.07
    readonly property real cellSize: (gridSize - 2 * cellGap) / 3
    readonly property real cellRadius: cellSize * 0.24
    // 轻微错位初始矢量，落定后归零成规整 3×3 九宫格。
    readonly property var cellSpec: [
        { row: 0, col: 0, ox: -1.00, oy: -0.92, alpha: 1.00, accent: false },
        { row: 0, col: 1, ox:  0.14, oy: -1.05, alpha: 1.00, accent: false },
        { row: 0, col: 2, ox:  1.05, oy: -0.82, alpha: 0.80, accent: false },
        { row: 1, col: 0, ox: -1.08, oy:  0.18, alpha: 1.00, accent: false },
        { row: 1, col: 1, ox: -0.34, oy: -0.44, alpha: 1.00, accent: false },
        { row: 1, col: 2, ox:  1.08, oy:  0.16, alpha: 0.62, accent: false },
        { row: 2, col: 0, ox: -0.86, oy:  1.00, alpha: 0.80, accent: false },
        { row: 2, col: 1, ox: -0.14, oy:  1.08, alpha: 0.62, accent: false },
        { row: 2, col: 2, ox:  1.00, oy:  1.00, alpha: 1.00, accent: true }
    ]

    visible: matches
    width: parent.width
    implicitHeight: content.implicitHeight + g.large * 2 + g.tiny

    function easeOutBack(t) {
        const c1 = 1.35
        const u = t - 1
        return 1 + (c1 + 1) * u * u * u + c1 * u * u
    }

    function easeOutCubic(t) {
        const u = 1 - t
        return 1 - u * u * u
    }

    function stopMotion() {
        introAnim.stop()
        sweepAnim.stop()
        introProgress = 1.0
        sweepProgress = -1.0
    }

    function playIntro() {
        sweepAnim.stop()
        sweepProgress = -1.0
        if (!active || !g.duration) {
            introAnim.stop()
            introProgress = 1.0
            return
        }
        introAnim.restart()
    }

    function triggerSweep(strong) {
        if (!active || !g.duration || introAnim.running)
            return
        sweepStrength = strong ? 0.14 : 0.09
        sweepAnim.restart()
    }

    onActiveChanged: {
        if (active)
            playIntro()
        else
            stopMotion()
    }

    readonly property int motionDuration: g.duration
    onMotionDurationChanged: if (!motionDuration) stopMotion()

    NumberAnimation {
        id: introAnim
        target: hero
        property: "introProgress"
        from: 0.0
        to: 1.0
        duration: g.duration ? 450 : 0
        easing.type: Easing.Linear
    }

    NumberAnimation {
        id: sweepAnim
        target: hero
        property: "sweepProgress"
        from: -0.25
        to: 1.35
        duration: g.duration ? 420 : 0
        easing.type: Easing.InOutCubic
        onFinished: hero.sweepProgress = -1.0
    }

    // 精密微网格暗纹背景：中性低对比细线与四边渐隐，自然融入主画布。
    Item {
        id: backdrop
        anchors.fill: parent
        clip: true
        readonly property int pitch: 20
        readonly property color lineColor: Qt.alpha(g.text, g.mode === "dark" ? 0.055 : 0.048)
        readonly property color nodeColor: Qt.alpha(g.text, g.mode === "dark" ? 0.13 : 0.10)

        Repeater {
            model: backdrop.width > 0 ? Math.ceil(backdrop.width / backdrop.pitch) + 1 : 0
            Rectangle {
                required property int index
                x: index * backdrop.pitch
                width: 1
                height: backdrop.height
                color: backdrop.lineColor
            }
        }
        Repeater {
            model: backdrop.height > 0 ? Math.ceil(backdrop.height / backdrop.pitch) + 1 : 0
            Rectangle {
                required property int index
                y: index * backdrop.pitch
                width: backdrop.width
                height: 1
                color: backdrop.lineColor
            }
        }
        Repeater {
            model: backdrop.width > 0 && backdrop.height > 0 ? Math.ceil(backdrop.width / (backdrop.pitch * 2)) : 0
            Item {
                required property int index
                readonly property int colIndex: index
                Repeater {
                    model: backdrop.height > 0 ? Math.ceil(backdrop.height / (backdrop.pitch * 2)) : 0
                    Rectangle {
                        required property int index
                        x: colIndex * backdrop.pitch * 2 - 1
                        y: index * backdrop.pitch * 2 - 1
                        width: 3
                        height: 3
                        radius: 1.5
                        color: backdrop.nodeColor
                    }
                }
            }
        }
        Rectangle {
            anchors.top: parent.top
            width: parent.width
            height: Math.min(48, parent.height * 0.36)
            gradient: Gradient {
                GradientStop { position: 0.0; color: g.canvas }
                GradientStop { position: 0.5; color: Qt.alpha(g.canvas, 0.45) }
                GradientStop { position: 1.0; color: Qt.alpha(g.canvas, 0) }
            }
        }
        Rectangle {
            anchors.bottom: parent.bottom
            width: parent.width
            height: Math.min(48, parent.height * 0.36)
            gradient: Gradient {
                GradientStop { position: 0.0; color: Qt.alpha(g.canvas, 0) }
                GradientStop { position: 0.5; color: Qt.alpha(g.canvas, 0.45) }
                GradientStop { position: 1.0; color: g.canvas }
            }
        }
        Rectangle {
            anchors.left: parent.left
            width: Math.min(60, parent.width * 0.20)
            height: parent.height
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: g.canvas }
                GradientStop { position: 0.5; color: Qt.alpha(g.canvas, 0.45) }
                GradientStop { position: 1.0; color: Qt.alpha(g.canvas, 0) }
            }
        }
        Rectangle {
            anchors.right: parent.right
            width: Math.min(140, parent.width * 0.38)
            height: parent.height
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: Qt.alpha(g.canvas, 0) }
                GradientStop { position: 0.55; color: Qt.alpha(g.canvas, 0.55) }
                GradientStop { position: 1.0; color: g.canvas }
            }
        }
    }

    Flow {
        id: content
        x: hero.narrow ? g.small : g.inset
        y: g.large
        width: parent.width - 2 * x
        spacing: hero.narrow ? g.medium : g.large + g.tiny

        Item {
            id: logoSlot
            width: hero.tileSize
            height: hero.narrow ? hero.tileSize : Math.max(hero.tileSize, heroCopy.implicitHeight)

            Item {
                id: logoTile
                width: hero.tileSize
                height: hero.tileSize
                y: hero.narrow ? 0 : Math.round((parent.height - height) / 2)

                // 轻微立体层次，不引入高饱和发光。
                Rectangle {
                    y: 2
                    width: parent.width
                    height: parent.height
                    radius: hero.narrow ? 14 : 18
                    color: Qt.alpha(g.shadow, g.mode === "dark" ? 0.35 : 0.14)
                }
                Rectangle {
                    anchors.fill: parent
                    radius: hero.narrow ? 14 : 18
                    color: g.card
                    border.width: 1
                    // 只过渡悬停权重，切主题时边框色立即同步，不残留上一主题。
                    property real hoverLevel: logoHover.containsMouse ? 1 : 0
                    Behavior on hoverLevel { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                    border.color: Qt.tint(g.line, Qt.alpha(g.text, hoverLevel * (g.mode === "dark" ? 0.24 : 0.18)))
                }

                // 3×3 矢量九宫格标识：中心格固定实色 g.text，兼顾品牌识别与对比度检测。
                Item {
                    id: aboutIcon
                    objectName: "aboutIcon"
                    anchors.centerIn: parent
                    width: hero.gridSize
                    height: hero.gridSize

                    Repeater {
                        model: hero.cellSpec
                        delegate: Rectangle {
                            id: cell
                            required property int index
                            required property var modelData
                            readonly property int diag: modelData.row + modelData.col
                            readonly property real delay: diag * 0.105
                            readonly property real raw: Math.max(0, Math.min(1, (hero.introProgress - delay) / 0.58))
                            readonly property real eased: hero.easeOutBack(raw)
                            readonly property real fade: hero.easeOutCubic(raw)
                            readonly property real spread: hero.gridSize * 0.155
                            readonly property real sweepDist: Math.abs(hero.sweepProgress - diag / 4.0)
                            readonly property real wave: hero.sweepProgress >= -0.2 && sweepDist < 0.42
                                ? 0.5 * (1 + Math.cos(Math.PI * sweepDist / 0.42))
                                : 0.0
                            readonly property real baseAlpha: modelData.alpha

                            width: hero.cellSize
                            height: hero.cellSize
                            radius: hero.cellRadius
                            x: modelData.col * (hero.cellSize + hero.cellGap) + modelData.ox * spread * (1 - eased)
                            y: modelData.row * (hero.cellSize + hero.cellGap) + modelData.oy * spread * (1 - eased) - wave * 1.6
                            scale: (0.64 + 0.36 * eased) + wave * hero.sweepStrength
                            rotation: ((index % 2 === 0 ? -1 : 1) * (8 + (index % 3) * 3)) * (1 - eased)
                            color: modelData.accent ? g.accent : g.text
                            opacity: (baseAlpha + (1 - baseAlpha) * wave * 0.85) * (0.34 + 0.66 * fade)
                            antialiasing: true
                        }
                    }
                }

                MouseArea {
                    id: logoHover
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onEntered: hero.triggerSweep(false)
                    onClicked: hero.triggerSweep(true)
                }
            }
        }

        Column {
            id: heroCopy
            width: hero.narrow ? parent.width : parent.width - logoSlot.width - parent.spacing
            spacing: g.small

            GeminiText {
                width: parent.width
                text: "GridStruct-V2"
                font.pixelSize: hero.narrow ? g.titleSize + 2 : g.titleSize + 6
                font.weight: Font.DemiBold
                font.letterSpacing: -0.3
                color: g.text
            }

            Flow {
                width: parent.width
                spacing: g.small

                Rectangle {
                    id: versionBadge
                    height: 26
                    width: Math.min(parent.width, versionLabel.implicitWidth + g.medium * 2)
                    radius: height / 2
                    color: g.card
                    border.width: 1
                    border.color: g.line

                    GeminiText {
                        id: versionLabel
                        objectName: "identityVersion"
                        anchors.centerIn: parent
                        width: Math.min(implicitWidth, parent.width - g.medium * 2)
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        wrapMode: Text.NoWrap
                        text: "v" + hero.version + " · Windows 便携版"
                        note: true
                        font.weight: Font.Medium
                    }
                }

                AbstractButton {
                    id: copyVersion
                    objectName: "copyVersion"
                    width: 26
                    height: 26
                    hoverEnabled: true
                    Accessible.name: "复制版本号"
                    ToolTip.visible: hovered
                    ToolTip.text: "复制版本号"
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                    background: Rectangle {
                        radius: height / 2
                        property real highlight: copyVersion.down ? 1.5 : copyVersion.hovered ? 1 : 0
                        Behavior on highlight { NumberAnimation { duration: g.duration; easing.type: Easing.OutCubic } }
                        color: highlight <= 1
                            ? Qt.tint(g.card, Qt.alpha(g.hover, highlight))
                            : Qt.tint(g.hover, Qt.alpha(g.selected, highlight - 1))
                        border.width: 1
                        border.color: copyVersion.hovered ? Qt.alpha(g.text, g.mode === "dark" ? 0.24 : 0.18) : g.line
                    }
                    contentItem: Item {
                        GeminiIcon {
                            anchors.centerIn: parent
                            name: "copy"
                            width: 14
                            height: 14
                            role: copyVersion.hovered ? "text" : "note"
                        }
                    }
                    GeminiFocus {}
                }
            }

            GeminiText {
                width: parent.width
                topPadding: g.tiny
                note: true
                text: "截图、文档识别与翻译均在本机离线完成"
            }
        }
    }
}
