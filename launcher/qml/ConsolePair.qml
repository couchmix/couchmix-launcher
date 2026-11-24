// PlayStation 4 / PlayStation 5 Remote Play pairing flow:
// Discovered console picker, 8-digit PIN display, controller keypad, and pairing status.
import QtQuick

Fader {
    id: pair
    readonly property real u: root.u
    readonly property var info: backend.consolePair || ({})
    readonly property var discovered: info.discovered || []
    readonly property var keypad: info.keypad || []
    readonly property real edge: surface.contentInset

    WidePane {
        id: surface
        contentBottom: Math.max(leftCol.y + leftCol.height, rightCol.y + rightCol.height)
    }

    PaneHeading {
        pane: surface
        text: "Pair PlayStation"
    }

    // Left side: console info, discovered list, and instructions
    Column {
        id: leftCol
        x: pair.edge
        y: 236 * pair.u
        width: 780 * pair.u
        spacing: 22 * pair.u

        Text {
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: "On your PlayStation, open Settings → System → Remote Play → Link Device to view the 8-digit PIN."
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 28 * pair.u
        }

        Rectangle {
            width: parent.width
            height: 150 * pair.u
            radius: 18 * pair.u
            color: Theme.raised

            Column {
                anchors.fill: parent
                anchors.margins: 24 * pair.u
                spacing: 12 * pair.u

                Text {
                    textFormat: Text.PlainText
                    text: "TARGET CONSOLE"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 20 * pair.u
                }

                Text {
                    objectName: "pairHostSummary"
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: (pair.info.host_ip || "") !== ""
                          ? ((pair.info.host_name || "PlayStation")
                             + " · " + (pair.info.host_type || "ps5").toUpperCase()
                             + " (" + pair.info.host_ip + ")")
                          : (pair.info.discovering === true
                             ? "Scanning LAN for PlayStation consoles..."
                             : "No PlayStation found on LAN yet.")
                    color: (pair.info.host_ip || "") !== "" ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 28 * pair.u
                }

                Text {
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: "Press Y to toggle PIN / PSN Account ID · LB/RB to switch discovered consoles"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 22 * pair.u
                }
            }
        }

        Column {
            visible: pair.discovered.length > 0
            width: parent.width
            spacing: 10 * pair.u

            Text {
                textFormat: Text.PlainText
                text: "Discovered on local network:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * pair.u
            }

            Repeater {
                model: pair.discovered
                delegate: Rectangle {
                    required property var modelData
                    width: parent.width
                    height: 54 * pair.u
                    radius: 14 * pair.u
                    color: modelData.selected === true ? Theme.focusTint : Theme.raised
                    Text {
                        x: 20 * pair.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: (modelData.host_name || "PlayStation")
                              + " (" + (modelData.host_type || "ps5").toUpperCase() + ") · "
                              + (modelData.host_ip || "")
                        color: modelData.selected === true ? Theme.focusText : Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 24 * pair.u
                    }
                }
            }
        }

        Text {
            objectName: "pairPsnHint"
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: (pair.info.psn_hint || "Paste or type your Base64 PSN Account ID") + " before pairing."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * pair.u
        }

        Text {
            objectName: "pairStatus"
            visible: pair.info.pairing === true || (pair.info.error || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: pair.info.pairing === true ? "Pairing with PlayStation..." : (pair.info.error || "")
            color: pair.info.pairing === true ? Theme.sky : Theme.coral
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * pair.u
        }
    }

    // Right side: PSN Account ID field + 8-digit PIN display + 4x3 numeric keypad + Pair console button
    Column {
        id: rightCol
        x: pair.edge + 840 * pair.u
        y: 236 * pair.u
        width: pair.width - x - pair.edge
        spacing: 16 * pair.u

        Ringed {
            id: psnField
            objectName: "pairPsnField"
            width: parent.width
            height: 102 * pair.u
            focused: pair.info.edit_field === "psn_account_id" && !root.modalOpen && pair.info.pairing !== true
            fill: focused ? Theme.focusTint : Theme.raised

            Rectangle {
                anchors.fill: parent
                radius: parent.radius
                color: "transparent"
                border.width: 2 * pair.u
                border.color: psnField.focused ? Theme.ring
                              : ((pair.info.error || "") !== "" && (pair.info.psn_account_id || "") === ""
                                 ? Theme.coral
                                 : (pair.info.psn_ready === true ? Theme.accent : Theme.raised2))
            }

            Column {
                anchors.fill: parent
                anchors.leftMargin: 20 * pair.u
                anchors.rightMargin: 20 * pair.u
                anchors.topMargin: 12 * pair.u
                anchors.bottomMargin: 12 * pair.u
                spacing: 6 * pair.u

                Row {
                    width: parent.width
                    spacing: 10 * pair.u

                    Text {
                        textFormat: Text.PlainText
                        text: "PSN ACCOUNT ID"
                        color: psnField.focused ? Theme.focusDetail : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 18 * pair.u
                    }

                    Text {
                        textFormat: Text.PlainText
                        text: psnField.focused ? "· Active (Y for PIN)" : "· Press Y or ↑ to edit"
                        color: psnField.focused ? Theme.focusText : Theme.muted
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 18 * pair.u
                    }
                }

                Text {
                    objectName: "pairPsnAccountId"
                    width: parent.width
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: (pair.info.psn_account_id || "") !== ""
                          ? pair.info.psn_account_id
                          : (pair.info.psn_hint || "Paste or type your Base64 PSN Account ID")
                    color: (pair.info.psn_account_id || "") !== ""
                           ? psnField.labelColor
                           : (psnField.focused ? Theme.focusDetail : Theme.muted)
                    font.family: Theme.sans
                    font.weight: (pair.info.psn_account_id || "") !== "" ? Theme.bold : Theme.medium
                    font.pixelSize: 25 * pair.u
                }
            }
        }

        Rectangle {
            width: parent.width
            height: 82 * pair.u
            radius: 18 * pair.u
            color: Theme.raised
            border.width: 2 * pair.u
            border.color: pair.info.pin_ready === true ? Theme.accent
                          : ((pair.info.edit_field || "pin") === "pin" ? Theme.ring : Theme.raised2)

            Text {
                objectName: "pairPinDisplay"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.pin_display || "• • • • • • • •"
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 40 * pair.u
                font.letterSpacing: 4 * pair.u
            }
        }

        Grid {
            id: keypadGrid
            objectName: "pairKeypad"
            width: parent.width
            columns: 3
            columnSpacing: 14 * pair.u
            rowSpacing: 12 * pair.u
            readonly property real keyW: (width - 2 * columnSpacing) / 3

            Repeater {
                model: pair.keypad
                delegate: Ringed {
                    required property var modelData
                    width: keypadGrid.keyW
                    height: 70 * pair.u
                    focused: modelData.focused === true && !root.modalOpen && pair.info.pairing !== true
                    fill: focused ? Theme.focusTint : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: modelData.label || ""
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 30 * pair.u
                    }
                }
            }
        }

        Ringed {
            objectName: "pairSubmitButton"
            width: parent.width
            height: 76 * pair.u
            focused: pair.info.pair_focused === true && !root.modalOpen && pair.info.pairing !== true
            fill: focused ? Theme.focusTint : (pair.info.pair_ready === true ? Theme.accent : Theme.raised)
            Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: pair.info.pairing === true ? "Pairing..." : "Pair console"
                color: parent.focused ? Theme.focusText : (pair.info.pair_ready === true ? Theme.onAccent : Theme.muted)
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 30 * pair.u
            }
        }
    }
}
