import QtQuick

Text {
    property bool note: false
    color: note ? g.note : g.text
    font.pixelSize: note ? g.noteSize : g.bodySize
    font.weight: note ? Font.Normal : Font.Medium
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    verticalAlignment: Text.AlignVCenter
}
