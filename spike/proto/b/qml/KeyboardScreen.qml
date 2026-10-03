// Add a game: the URL field and the on-screen keyboard. The keyboard's
// logic is spike/launcher/osk.py, run by the backend; this draws its
// layout and moves a highlight to the focused key in 150 ms.
import QtQuick

Item {
    id: kbs
    property bool active

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * margin - 11 * gap) / 12
    readonly property real keyH: 92 * u
    readonly property var focusKey: backend.kbFocus

    opacity: active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity {
        NumberAnimation { duration: 180; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("screen", running) }
    }

    function press(a) {
        if (a === "up") backend.kbMove(0, -1)
        else if (a === "down") backend.kbMove(0, 1)
        else if (a === "left") backend.kbMove(-1, 0)
        else if (a === "right") backend.kbMove(1, 0)
        else if (a === "confirm") backend.kbPress()
        else if (a === "y") backend.kbShiftToggle()
        else if (a === "x") backend.kbBackspace()
        else if (a === "lb") backend.kbCaret(-1)
        else if (a === "rb") backend.kbCaret(1)
        else if (a === "start") backend.kbSubmit()
        else if (a === "back") root.setScreen("library")
    }

    Text {
        x: kbs.margin
        y: 56 * kbs.u
        text: "Add a game"
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * kbs.u
        font.bold: true
    }
    Text {
        x: kbs.margin
        y: 140 * kbs.u
        text: "Type the address of the game's cartridge (.wasc)."
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 32 * kbs.u
    }

    Rectangle {
        id: field
        x: kbs.margin
        y: 210 * kbs.u
        width: kbs.width - 2 * kbs.margin
        height: 112 * kbs.u
        radius: 16 * kbs.u
        color: root.cPanel

        TextMetrics {
            id: before
            font: fieldText.font
            text: backend.kbText.substring(0, backend.kbCursor)
        }

        Item {
            id: clipper
            anchors.fill: parent
            anchors.leftMargin: 28 * kbs.u
            anchors.rightMargin: 28 * kbs.u
            clip: true
            // Scroll so the caret stays in the field.
            readonly property real caretX: before.advanceWidth
            readonly property real shift: Math.max(0, caretX - width + 8 * kbs.u)

            Text {
                id: fieldText
                x: -clipper.shift
                anchors.verticalCenter: parent.verticalCenter
                text: backend.kbText
                color: root.cFg
                font.family: root.mono
                font.pixelSize: 44 * kbs.u
            }
            Rectangle {
                x: clipper.caretX - clipper.shift
                anchors.verticalCenter: parent.verticalCenter
                width: 4 * kbs.u
                height: 60 * kbs.u
                color: root.cAccent
            }
        }
    }

    Item {
        id: keys
        x: kbs.margin
        y: 370 * kbs.u
        width: kbs.width - 2 * kbs.margin

        Repeater {
            model: backend.kbLayout
            delegate: Rectangle {
                required property var modelData
                x: modelData.col * (kbs.colW + kbs.gap)
                y: modelData.row * (kbs.keyH + kbs.gap)
                width: modelData.span * kbs.colW + (modelData.span - 1) * kbs.gap
                height: kbs.keyH
                radius: 12 * kbs.u
                color: modelData.action === "done" ? "#36684a"
                     : modelData.action === "shift" && backend.kbShift ? root.cPanelHi : root.cPanel
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 12 * kbs.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    text: backend.kbShift ? parent.modelData.upper : parent.modelData.label
                    color: root.cFg
                    font.family: parent.modelData.label.length > 1 ? root.sans : root.mono
                    font.pixelSize: (parent.modelData.label.length > 1 ? 30 : 40) * kbs.u
                }
            }
        }
    }

    // The focus: a ring that moves to the focused key, or to the field.
    Rectangle {
        id: ring
        readonly property bool onField: kbs.focusKey.row < 0
        color: "transparent"
        border.color: root.cAccent
        border.width: 5 * kbs.u
        radius: 14 * kbs.u
        x: onField ? field.x - 6 * kbs.u : keys.x + kbs.focusKey.col * (kbs.colW + kbs.gap) - 6 * kbs.u
        y: onField ? field.y - 6 * kbs.u : keys.y + kbs.focusKey.row * (kbs.keyH + kbs.gap) - 6 * kbs.u
        width: (onField ? field.width : kbs.focusKey.span * kbs.colW + (kbs.focusKey.span - 1) * kbs.gap) + 12 * kbs.u
        height: (onField ? field.height : kbs.keyH) + 12 * kbs.u
        Behavior on x { NumberAnimation { duration: 150; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on y { NumberAnimation { duration: 150; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on width { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
        Behavior on height { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
    }

    Text {
        x: kbs.margin
        y: keys.y + 6 * (kbs.keyH + kbs.gap) + 24 * kbs.u
        width: kbs.width - 2 * kbs.margin
        text: backend.kbNote
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 30 * kbs.u
        wrapMode: Text.WordWrap
    }
}
