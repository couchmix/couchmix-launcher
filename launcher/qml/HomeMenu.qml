// Home over the paused game: the whole screen dims (the window is
// translucent, so the game shows through) and the menu slides in.
import QtQuick

Item {
    id: home
    property bool shown
    readonly property real u: root.u
    readonly property var info: backend.menu

    visible: shown

    onShownChanged: {
        if (shown) {
            fadeIn.restart()
        } else {
            fadeIn.stop()
            dim.opacity = 0
            panel.opacity = 0
            panel.offset = -60 * u
        }
    }

    Rectangle {
        id: dim
        anchors.fill: parent
        color: "black"
        opacity: 0
    }

    ParallelAnimation {
        id: fadeIn
        onRunningChanged: backend.anim("dim", running)
        NumberAnimation { target: dim; property: "opacity"; from: 0; to: 0.7; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: panel; property: "opacity"; from: 0; to: 1; duration: 180; easing.type: Easing.OutCubic }
        NumberAnimation { target: panel; property: "offset"; from: -60 * home.u; to: 0; duration: 220; easing.type: Easing.OutCubic }
    }

    Item {
        id: panel
        property real offset: -60 * home.u
        opacity: 0
        x: 140 * home.u + offset
        width: 760 * home.u
        height: parent.height

        Text {
            id: title
            y: 220 * home.u  // five items and a notice fit above the hints
            width: parent.width
            text: home.info.name || ""
            color: "white"
            font.family: root.sans
            font.pixelSize: 56 * home.u
            font.bold: true
            elide: Text.ElideRight
        }
        Text {
            id: sub
            anchors.top: title.bottom
            anchors.topMargin: 8 * home.u
            text: "Paused"
            color: "#c8ccd8"
            font.family: root.sans
            font.pixelSize: 34 * home.u
        }

        Menu {
            id: list
            anchors.top: sub.bottom
            anchors.topMargin: 48 * home.u
            width: parent.width
            labels: home.info.items || []
            current: home.info.focus || 0
            animate: home.shown && !root.frozen
            idle: "#c0242836"
            rowH: 88 * home.u
            step: 104 * home.u
            fontSize: 38 * home.u
        }

        Text {
            anchors.top: list.bottom
            anchors.topMargin: 28 * home.u
            width: 1200 * home.u
            visible: text !== ""
            text: home.info.notice || ""
            color: root.cAccent
            font.family: root.sans
            font.pixelSize: 32 * home.u
            wrapMode: Text.Wrap
        }
    }

    Hints {
        anchors.right: parent.right
        anchors.rightMargin: 120 * home.u
        y: parent.height - 76 * home.u
        hints: backend.dialog.kind === undefined ? backend.hints : []
        opacity: panel.opacity
    }
}
