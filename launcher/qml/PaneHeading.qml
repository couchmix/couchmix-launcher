import QtQuick

// Align the visible letters to the same inset as cover art and form controls.
Text {
    id: title
    required property WidePane pane
    x: pane.contentInset - metrics.tightBoundingRect.x
    y: pane.contentTop - baselineOffset - metrics.tightBoundingRect.y
    width: parent.width - 2 * pane.contentInset
    textFormat: Text.PlainText
    color: Theme.text
    font.family: Theme.sans
    font.weight: Theme.bold
    font.pixelSize: 48 * pane.u
    font.letterSpacing: -0.48 * pane.u
    TextMetrics { id: metrics; font: title.font; text: title.text }
}
