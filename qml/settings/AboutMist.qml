pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: field
    objectName: "aboutMist"
    required property bool running
    readonly property bool dark: g.mode === "dark"
    property real phase: 0
    readonly property real drift: Math.sin(phase)
    readonly property real breath: Math.cos(phase)
    clip: true

    NumberAnimation on phase {
        running: field.running
        from: 0
        to: Math.PI * 2
        duration: 56 * g.duration
        loops: Animation.Infinite
    }

    // 径向渐变只在换色时重绘。每帧只移动和拉伸缓存纹理，兼容软件渲染。
    component Mist: Canvas {
        id: layer
        property real angle: 0
        required property color tone
        required property real span
        required property real depth
        width: g.header * 4
        height: width
        smooth: true
        onToneChanged: requestPaint()
        transform: [
            Scale {
                origin.x: layer.width / 2
                origin.y: layer.height / 2
                xScale: layer.span / layer.width
                yScale: layer.depth / layer.height
            },
            Rotation {
                origin.x: layer.width / 2
                origin.y: layer.height / 2
                angle: layer.angle
            }
        ]
        onPaint: {
            const ctx = getContext("2d")
            const r = width / 2
            const fog = ctx.createRadialGradient(r, r, 0, r, r, r)
            fog.addColorStop(0, tone)
            fog.addColorStop(0.36, Qt.alpha(tone, 0.72))
            fog.addColorStop(0.72, Qt.alpha(tone, 0.18))
            fog.addColorStop(1, Qt.alpha(tone, 0))
            ctx.clearRect(0, 0, width, height)
            ctx.fillStyle = fog
            ctx.fillRect(0, 0, width, height)
        }
    }

    Mist {
        tone: g.aboutMist
        span: field.width * 1.14
        depth: field.height * 1.8
        x: field.width * (0.59 + 0.16 * field.drift) - width / 2
        y: field.height * (0.56 - 0.14 * field.breath) - height / 2
        opacity: 0.5 + 0.1 * field.breath
        angle: -9 + 5 * field.drift
    }
    Mist {
        tone: g.aboutShade
        span: field.width
        depth: field.height * 1.1
        x: field.width * (0.77 - 0.12 * field.drift) - width / 2
        y: field.height * (0.78 + 0.1 * field.breath) - height / 2
        opacity: field.dark ? 0.68 : 0.5
        angle: -16 + 4 * field.breath
    }
    Mist {
        tone: g.aboutSilk
        span: field.width * 0.88
        depth: field.height * 1.5
        x: field.width * (0.25 - 0.09 * field.breath) - width / 2
        y: field.height * (0.44 + 0.12 * field.drift) - height / 2
        opacity: field.dark ? 0.12 : 0.94
    }
    Mist {
        tone: g.aboutSilk
        span: field.width * 1.06
        depth: field.height * 0.42
        x: field.width * (0.54 + 0.18 * field.drift) - width / 2
        y: field.height * (0.58 + 0.16 * field.breath) - height / 2
        angle: -13 - 6 * field.drift
        opacity: (field.dark ? 0.22 : 0.85) * (0.8 + 0.2 * field.drift)
    }

    component Fade: Rectangle {
        id: fade
        property bool horizontal: false
        anchors.fill: parent
        gradient: Gradient {
            orientation: fade.horizontal ? Gradient.Horizontal : Gradient.Vertical
            GradientStop { position: 0; color: g.canvas }
            GradientStop { position: 0.25; color: Qt.alpha(g.canvas, 0) }
            GradientStop { position: 0.7; color: Qt.alpha(g.canvas, 0) }
            GradientStop { position: 1; color: g.canvas }
        }
    }
    Fade {}
    Fade { horizontal: true }
}
