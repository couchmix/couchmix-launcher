import QtQuick

// A full-width work surface. Bounds refer to content in page coordinates.
Item {
    property bool sharedGlass: false
    readonly property real u: root.u
    readonly property alias padding: background.padding

    readonly property real contentInset: root.pageMargin
    readonly property real contentTop: root.pagePaneTop + (sharedGlass ? padding : 0)
    required property real contentBottom

    readonly property real availableContentHeight: parent.height - 120 * u - contentTop - padding

    x: contentInset - padding
    y: contentTop - padding
    width: parent.width - 2 * x
    height: contentBottom - contentTop + 2 * padding
    RoomGlass {
        id: background
        anchors.fill: parent
        visible: !parent.sharedGlass
    }
}
