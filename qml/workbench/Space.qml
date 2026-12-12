import QtQuick

Rectangle {
    id: space
    property real pitch: 20
    property point origin
    property var cards: []
    color: g.mode === "dark" ? g.canvas : g.sidebar
    onPitchChanged: dots.requestPaint()
    onOriginChanged: dots.requestPaint()
    Canvas {
        id: dots
        anchors.fill: parent
        property color ink: g.dot
        onInkChanged: requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            const step = space.pitch
            const x0 = (space.origin.x % step + step) % step
            const y0 = (space.origin.y % step + step) % step
            ctx.clearRect(0, 0, width, height)
            ctx.fillStyle = ink
            ctx.beginPath()
            for (let y = y0; y < height; y += step) {
                for (let x = x0; x < width; x += step) {
                    ctx.moveTo(x + 1, y)
                    ctx.arc(x, y, 0.95, 0, 2 * Math.PI)
                }
            }
            ctx.fill()
        }
    }
    Repeater {
        model: space.cards.length
        Rectangle {
            required property int index
            readonly property var card: space.cards[index]
            x: card.x
            y: card.y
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
