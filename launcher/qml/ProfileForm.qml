// Add profile and Edit profile (milestone 017), built as Add a game is: the
// heading and a line on what to do, the name's field with the avatar as it
// will be beside it, one line under it (what went wrong, what's
// happening), then the colour row and the name keyboard (osk.NAMES). The
// chosen colour has a tick in its ink. Edit profile has Delete profile at
// the colour row's right end. The focus is the ring with its gap of
// ground, on the field, a colour, Delete profile or a key, moving in
// 150 ms. The logic is couchmix_launcher/profiles.py, run by the backend.
import QtQuick

Fader {
    id: form

    readonly property real u: root.u
    readonly property real edge: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 72 * u
    readonly property real dot: 64 * u
    readonly property real dotGap: 24 * u
    readonly property var f: backend.pform
    readonly property bool shift: f.shift === true
    readonly property var colors: f.colors || []

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    RoomGlass {
        x: form.edge - 24 * form.u
        y: 136 * form.u
        width: form.width - 2 * x
        height: keys.y + keys.height + 24 * form.u - y
        visible: form.f.area !== "avatars"
    }

    Text {
        x: form.edge
        y: 160 * form.u
        textFormat: Text.PlainText
        text: form.f.area === "avatars" ? "Choose avatar" : form.f.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * form.u
        font.letterSpacing: -0.48 * form.u
    }
    Item {
        anchors.fill: parent
        visible: form.f.area !== "avatars"
        Text {
            x: form.edge
            y: 222 * form.u
            textFormat: Text.PlainText
            text: form.f.line || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * form.u
        }

        Avatar {
            id: preview
            objectName: "profilePreview"
            x: form.edge
            y: 276 * form.u
            width: 96 * form.u
            art: (form.f.avatar || {}).art || ""
            fill: (form.f.avatar || {}).fill || Theme.raised2
        }

        Rectangle {
            id: field
            objectName: "profileField"
            x: form.edge + 120 * form.u
            y: 276 * form.u
            width: form.width - 2 * form.edge - 120 * form.u
            height: 96 * form.u
            radius: 18 * form.u
            color: Theme.raised

            TextMetrics {
                id: before
                font: nameText.font
                text: form.f.before !== undefined ? form.f.before : (form.f.text || "").substring(0, form.f.cursor || 0)
            }
            Text {
                id: nameText
                x: 31 * form.u
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: form.f.text || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * form.u
            }
            Rectangle {
                objectName: "caret"
                x: nameText.x + before.advanceWidth
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * form.u
                height: 48 * form.u
                color: Theme.text
            }
        }

        // One line under the field: what went wrong, or what's happening.
        Item {
            id: note
            objectName: "profileNote"
            readonly property bool bad: form.f.tone === "bad"
            x: form.edge
            y: 388 * form.u
            width: form.width - 2 * form.edge
            height: 34 * form.u
            visible: (form.f.note || "") !== ""

            Icon {
                visible: note.bad
                anchors.verticalCenter: parent.verticalCenter
                width: 28 * form.u
                height: width
                path: note.bad ? Theme.icons.bad : ""
                color: Theme.coral
                stroke: 2.4
            }
            Text {
                x: note.bad ? 40 * form.u : 0
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x
                textFormat: Text.PlainText
                text: form.f.note || ""
                color: form.toneColor(form.f.tone)
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * form.u
                elide: Text.ElideRight
            }
        }

        // The colours, and Edit profile's Delete profile at the right.
        Item {
            id: swatches
            objectName: "profileColors"
            x: form.edge
            y: 440 * form.u
            width: form.width - 2 * form.edge
            height: form.dot

            Repeater {
                model: form.colors
                delegate: Rectangle {
                    required property int index
                    required property var modelData
                    objectName: "profileColor"
                    x: index * (form.dot + form.dotGap)
                    width: form.dot
                    height: width
                    radius: width / 2
                    color: modelData.fill
                    Icon {
                        visible: parent.modelData.chosen === true
                        anchors.centerIn: parent
                        width: 36 * form.u
                        height: width
                        path: Theme.icons.check
                        color: parent.modelData.ink
                        stroke: 2.6
                    }
                }
            }
            Rectangle {
                id: chooseAvatar
                x: form.colors.length * (form.dot + form.dotGap)
                width: avatarLabel.implicitWidth + 56 * form.u
                height: form.dot
                radius: height / 2
                color: Theme.raised
                Text {
                    id: avatarLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Choose avatar"
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * form.u
                }
            }
            Rectangle {
                id: del
                objectName: "profileDelete"
                visible: form.f.deletable === true
                anchors.right: parent.right
                width: delText.implicitWidth + 64 * form.u
                height: form.dot
                radius: height / 2
                color: Theme.raised
                Text {
                    id: delText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: "Delete profile"
                    color: Theme.coralOnPanel
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * form.u
                }
            }
        }

        Item {
            id: keys
            objectName: "profileKeys"
            x: form.edge
            y: 536 * form.u
            width: form.width - 2 * form.edge
            height: 5 * form.keyH + 4 * form.gap

            Repeater {
                model: backend.nameLayout
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool done: modelData.action === "done"
                    readonly property bool lit: modelData.action === "shift" && form.shift
                    readonly property bool word: modelData.label.length > 1
                    objectName: "key"
                    x: modelData.col * (form.colW + form.gap)
                    y: modelData.row * (form.keyH + form.gap)
                    width: modelData.span * form.colW + (modelData.span - 1) * form.gap
                    height: form.keyH
                    radius: 14 * form.u
                    color: done ? Theme.accent : lit ? Theme.text : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        width: parent.width - 16 * form.u
                        horizontalAlignment: Text.AlignHCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        // Done reads Next in the first-time setup (f.done).
                        text: parent.done && form.f.done ? form.f.done
                              : form.shift ? parent.modelData.upper : parent.modelData.label
                        color: parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                        font.family: Theme.sans
                        font.weight: parent.done ? Theme.bold : Theme.semibold
                        font.pixelSize: (parent.word ? 28 : 34) * form.u
                    }
                }
            }
        }

        // The focus: the accent ring and, inside it, 5 px of ground over the
        // edge of what's focused, moving to the next one.
        Item {
            id: ring
            objectName: "profileFocus"
            readonly property string area: form.f.area || "keys"
            readonly property int at: form.f.at || 0
            readonly property bool onDelete: area === "colors" && at > form.colors.length
            readonly property bool onAvatar: area === "colors" && at === form.colors.length
            readonly property bool animate: form.active && root.live
            readonly property real r: area === "field" ? field.radius
                                      : area === "colors" ? height / 2 : 14 * form.u
            x: area === "field" ? field.x
               : onDelete ? swatches.x + del.x
               : area === "colors" ? swatches.x + at * (form.dot + form.dotGap)
               : keys.x + (form.f.col || 0) * (form.colW + form.gap)
            y: area === "field" ? field.y : area === "colors" ? swatches.y
               : keys.y + Math.max(0, form.f.row || 0) * (form.keyH + form.gap)
            width: area === "field" ? field.width : onDelete ? del.width : onAvatar ? chooseAvatar.width : area === "colors" ? form.dot
                   : (form.f.span || 1) * form.colW + ((form.f.span || 1) - 1) * form.gap
            height: area === "field" ? field.height : area === "colors" ? form.dot : form.keyH
            Behavior on x { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
            Behavior on y { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
            Behavior on width { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }
            Behavior on height { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }

            Rectangle {
                x: -6 * form.u
                y: x
                width: parent.width + 12 * form.u
                height: parent.height + 12 * form.u
                radius: ring.r + 6 * form.u
                color: "transparent"
                border.width: 6 * form.u
                border.color: Theme.ring
            }
            Rectangle {
                anchors.fill: parent
                radius: ring.r
                color: "transparent"
                border.width: 5 * form.u
                border.color: Theme.ground
            }
        }
    }

    RoomGlass {
        anchors.fill: avatarGrid
        anchors.margins: -22 * form.u
        visible: form.f.area === "avatars"
    }

    Grid {
        id: avatarGrid
        objectName: "avatarGrid"
        anchors.horizontalCenter: parent.horizontalCenter
        y: 270 * form.u
        columns: form.f.avatarColumns || 8
        spacing: 18 * form.u
        Repeater {
            model: form.f.avatars || []
            delegate: Item {
                id: choice
                required property int index
                required property string modelData
                readonly property bool current: index === form.f.avatarCursor
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData
                Accessible.focused: current
                Accessible.checked: (form.f.avatar || {}).art === modelData
                width: 184 * form.u
                height: 148 * form.u

                Avatar {
                    anchors.centerIn: parent
                    width: 102 * form.u
                    art: choice.modelData
                    scale: choice.current ? 1.18 : 1
                    Behavior on scale {
                        enabled: form.active && root.live
                        NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic }
                    }
                }
                Rectangle {
                    visible: choice.current
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    width: 44 * form.u
                    height: 5 * form.u
                    radius: height / 2
                    color: Theme.text
                }
            }
        }
    }
}
