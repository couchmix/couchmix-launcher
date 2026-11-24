import QtQuick

// A full-width work surface. Bounds refer to content in page coordinates.
RoomGlass {
    readonly property real contentInset: root.pageMargin
    property real contentTop: root.pagePaneTop + padding
    required property real contentBottom

    readonly property real availableContentHeight: parent.height - 120 * u - contentTop - padding

    x: contentInset - horizontalPadding
    y: contentTop - padding
    width: parent.width - 2 * x
    height: contentBottom - contentTop + 2 * padding
}
