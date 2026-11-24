import QtQuick

// Two content slots on one surface: navigation or a summary, then details.
WidePane {
    id: pane
    property alias leading: leftSlot.data
    property alias trailing: rightSlot.data
    contentBottom: contentTop + Math.max(leftSlot.implicitHeight, rightSlot.implicitHeight)

    Column {
        id: leftSlot
        x: pane.horizontalPadding
        y: pane.padding
        width: 480 * pane.u
    }
    Column {
        id: rightSlot
        x: leftSlot.x + leftSlot.width + 120 * pane.u
        y: pane.padding
        width: pane.width - x - pane.horizontalPadding
    }
}
