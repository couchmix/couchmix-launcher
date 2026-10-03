// Home over the paused game: the whole screen dims (the window is
// translucent, so the game shows through) and the menu slides in.
import QtQuick

Item {
    id: home
    property bool shown
    property int index: 0
    readonly property real u: root.u
    readonly property var items: [["Resume", "resume"], ["Quit to library", "quit"], ["Force quit", "force_quit"]]

    visible: shown

    onShownChanged: {
        if (shown) {
            index = 0
            fadeIn.restart()
        } else {
            fadeIn.stop()
            dim.opacity = 0
            panel.opacity = 0
            panel.offset = -60 * u
        }
    }

    function press(a) {
        if (a === "up" || a === "down") {
            var i = (index + (a === "up" ? items.length - 1 : 1)) % items.length
            backend.focusMoved("home", index, i)
            index = i
        } else if (a === "confirm") {
            backend.menu(items[index][1])
        } else if (a === "back") {
            backend.menu("resume")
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
        NumberAnimation { target: dim; property: "opacity"; from: 0; to: 0.65; duration: 220; easing.type: Easing.OutCubic }
        NumberAnimation { target: panel; property: "opacity"; from: 0; to: 1; duration: 180; easing.type: Easing.OutCubic }
        NumberAnimation { target: panel; property: "offset"; from: -60 * home.u; to: 0; duration: 220; easing.type: Easing.OutCubic }
    }

    Item {
        id: panel
        property real offset: -60 * home.u
        opacity: 0
        x: 140 * home.u + offset
        width: 720 * home.u
        height: parent.height

        Text {
            id: title
            y: 300 * home.u
            width: parent.width
            text: backend.gameName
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

        Item {
            id: list
            anchors.top: sub.bottom
            anchors.topMargin: 48 * home.u
            width: parent.width

            Rectangle {
                width: list.width
                height: 88 * home.u
                radius: 16 * home.u
                color: root.cAccent
                y: home.index * 104 * home.u
                Behavior on y {
                    NumberAnimation { duration: 150; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) }
                }
            }
            Repeater {
                model: home.items
                delegate: Item {
                    required property int index
                    required property var modelData
                    y: index * 104 * home.u
                    width: list.width
                    height: 88 * home.u
                    Rectangle {
                        anchors.fill: parent
                        radius: 16 * home.u
                        color: "#c0242836"
                        visible: parent.index !== home.index
                    }
                    Text {
                        x: 36 * home.u
                        anchors.verticalCenter: parent.verticalCenter
                        text: parent.modelData[0]
                        color: parent.index === home.index ? root.cBg : "white"
                        font.family: root.sans
                        font.pixelSize: 38 * home.u
                        font.bold: true
                    }
                }
            }
        }
    }
}
