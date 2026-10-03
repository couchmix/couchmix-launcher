// Add a game: the address field and the on-screen keyboard. The keyboard's
// logic is couchmix_launcher/osk.py, run by the backend; this draws its
// layout and moves a ring to the focused key (or the field) in 150 ms.
import QtQuick

Fader {
    id: kbs

    readonly property real u: root.u
    readonly property real margin: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * margin - 11 * gap) / 12
    readonly property real keyH: 80 * u
    readonly property var kb: backend.kb
    readonly property bool shift: kb.shift === true

    Text {
        x: kbs.margin
        y: 48 * kbs.u
        text: "Add a game"
        color: root.cFg
        font.family: root.sans
        font.pixelSize: 56 * kbs.u
        font.bold: true
    }
    Text {
        x: kbs.margin
        y: 128 * kbs.u
        text: "Type the address of a .wasc file. A keyboard works too, and Ctrl+V pastes."
        color: root.cDim
        font.family: root.sans
        font.pixelSize: 30 * kbs.u
    }

    Rectangle {
        id: field
        x: kbs.margin
        y: 190 * kbs.u
        width: kbs.width - 2 * kbs.margin
        height: 104 * kbs.u
        radius: 16 * kbs.u
        color: root.cPanel

        TextMetrics {
            id: before
            font: fieldText.font
            text: (kbs.kb.text || "").substring(0, kbs.kb.cursor || 0)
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
                text: kbs.kb.text || ""
                color: root.cFg
                font.family: root.mono
                font.pixelSize: 42 * kbs.u
            }
            Rectangle {
                x: clipper.caretX - clipper.shift
                anchors.verticalCenter: parent.verticalCenter
                width: 4 * kbs.u
                height: 56 * kbs.u
                color: root.cAccent
            }
        }
        // Scrolled: the start of the address is off to the left.
        Text {
            visible: clipper.shift > 0
            x: 4 * kbs.u
            anchors.verticalCenter: parent.verticalCenter
            text: "…"
            color: root.cDim
            font.family: root.sans
            font.pixelSize: 36 * kbs.u
        }
    }

    // One line under the field: what went wrong, or what's happening.
    Text {
        x: kbs.margin
        y: field.y + field.height + 14 * kbs.u
        width: kbs.width - 2 * kbs.margin
        text: kbs.kb.note || ""
        color: root.tone(kbs.kb.tone)
        font.family: root.sans
        font.pixelSize: 30 * kbs.u
        elide: Text.ElideRight
    }

    Item {
        id: keys
        x: kbs.margin
        y: 356 * kbs.u
        width: kbs.width - 2 * kbs.margin

        Repeater {
            model: backend.kbLayout
            delegate: Rectangle {
                required property var modelData
                readonly property bool shiftKey: modelData.action === "shift"
                x: modelData.col * (kbs.colW + kbs.gap)
                y: modelData.row * (kbs.keyH + kbs.gap)
                width: modelData.span * kbs.colW + (modelData.span - 1) * kbs.gap
                height: kbs.keyH
                radius: 12 * kbs.u
                color: modelData.action === "done" ? "#36684a" : root.cPanel
                border.color: root.cAccent
                border.width: shiftKey && kbs.shift ? 4 * kbs.u : 0
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 12 * kbs.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    text: kbs.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.shiftKey && kbs.shift ? root.cAccent : root.cFg
                    font.family: parent.modelData.label.length > 1 ? root.sans : root.mono
                    font.pixelSize: (parent.modelData.label.length > 1 ? 28 : 40) * kbs.u
                }
            }
        }
    }

    // The focus: a ring that moves to the focused key, or to the field.
    Rectangle {
        id: ring
        readonly property bool onField: (kbs.kb.row === undefined ? -1 : kbs.kb.row) < 0
        readonly property int row: kbs.kb.row || 0
        readonly property int col: kbs.kb.col || 0
        readonly property int span: kbs.kb.span || 1
        readonly property bool animate: kbs.active && root.live
        color: "transparent"
        border.color: root.cAccent
        border.width: 5 * kbs.u
        radius: 14 * kbs.u
        x: onField ? field.x - 6 * kbs.u : keys.x + col * (kbs.colW + kbs.gap) - 6 * kbs.u
        y: onField ? field.y - 6 * kbs.u : keys.y + row * (kbs.keyH + kbs.gap) - 6 * kbs.u
        width: (onField ? field.width : span * kbs.colW + (span - 1) * kbs.gap) + 12 * kbs.u
        height: (onField ? field.height : kbs.keyH) + 12 * kbs.u
        Behavior on x { enabled: ring.animate; NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on y { enabled: ring.animate; NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on width { enabled: ring.animate; NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic } }
        Behavior on height { enabled: ring.animate; NumberAnimation { duration: root.quick; easing.type: Easing.OutCubic } }
    }
}
