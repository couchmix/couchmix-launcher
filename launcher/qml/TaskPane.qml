import QtQuick

// A compact vertical flow with room for the footer even as the list grows.
RoomGlass {
    id: pane
    default property alias content: stack.data
    anchors.horizontalCenter: parent.horizontalCenter
    y: Math.min(228 * u - padding, parent.height - 108 * u - height)
    width: 960 * u + 2 * horizontalPadding
    height: stack.implicitHeight + 2 * padding

    data: [
        Column {
            id: stack
            x: pane.horizontalPadding
            y: pane.padding
            width: pane.width - 2 * pane.horizontalPadding
        }
    ]
}
