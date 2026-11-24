import QtQuick

// A full-width work surface. Bounds refer to content in page coordinates.
Item {
    property bool sharedGlass: false
    readonly property real u: root.u
    readonly property alias padding: background.padding
    readonly property alias horizontalPadding: background.horizontalPadding

    readonly property real contentInset: root.pageMargin
    property real verticalPadding: padding
    property real contentTop: root.pagePaneTop + verticalPadding
    required property real contentBottom

    readonly property real availableContentHeight: parent.height - 120 * u - contentTop - verticalPadding

    x: contentInset - horizontalPadding
    y: contentTop - verticalPadding
    width: parent.width - 2 * x
    height: contentBottom - contentTop + 2 * verticalPadding
    RoomGlass {
        id: background
        anchors.fill: parent
        visible: !parent.sharedGlass
    }
}
