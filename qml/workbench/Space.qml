import QtQuick

Rectangle {
    id: space
    property real pitch: 20
    property point origin
    property var cards: []
    color: g.mode === "dark" ? g.canvas : g.sidebar
    onPitchChanged: dots.requestPaint()
    clip: true
    Canvas {
        id: dots
        // 多画一圈，平移只改变缓存纹理的位置。
        width: space.width + 40
        height: space.height + 40
        x: (space.origin.x % space.pitch + space.pitch) % space.pitch - space.pitch
        y: (space.origin.y % space.pitch + space.pitch) % space.pitch - space.pitch
        property color ink: g.dot
        onInkChanged: requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            const step = space.pitch
            ctx.clearRect(0, 0, width, height)
            ctx.fillStyle = ink
            for (let y = step; y < height; y += step) {
                for (let x = step; x < width; x += step)
                    ctx.fillRect(x - 0.8, y - 0.8, 1.6, 1.6)
            }
        }
    }
    Repeater {
        model: space.cards.length
        Rectangle {
            required property int index
            readonly property var card: space.cards[index]
            x: card.x + space.origin.x
            y: card.y + space.origin.y
            width: card.width
            height: card.height
            radius: g.cardRadius
            color: g.sheet
            Rectangle {
                x: g.inset
                y: parent.card.rule
                width: parent.width - 2 * x
                height: 1
                color: g.line
            }
        }
    }
}
