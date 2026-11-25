// QR LAN Drop: drag-and-drop games, PortMaster BYOD files, or LAN companion account linking.
import QtQuick

Fader {
    id: drop
    readonly property real u: root.u
    readonly property var info: backend.landrop || ({})
    readonly property bool activeServer: info.active === true
    readonly property bool starting: info.starting === true
    readonly property string authMode: info.auth_mode || ""
    readonly property bool authFlow: authMode === "retroachievements" || authMode === "gog"
    readonly property bool targeted: !authFlow && (info.target_game_id || "") !== ""
    readonly property var requiredFiles: info.required_files || []
    readonly property var presentFiles: info.present_files || []
    readonly property var missingFiles: info.missing_files || []
    readonly property bool allFilesReceived: info.all_files_received === true
    readonly property var drops: info.drops || []
    readonly property int maxVisibleDrops: targeted ? 2 : 4
    readonly property var visibleDrops: drops.length > maxVisibleDrops
                                        ? drops.slice(drops.length - maxVisibleDrops) : drops
    readonly property int hiddenDropsCount: Math.max(0, drops.length - maxVisibleDrops)
    readonly property int maxVisibleRequired: drops.length > 0 ? 2 : 5
    readonly property var visibleRequired: requiredFiles.length > maxVisibleRequired
                                           ? requiredFiles.slice(0, maxVisibleRequired) : requiredFiles
    readonly property int hiddenRequiredCount: Math.max(0, requiredFiles.length - maxVisibleRequired)
    readonly property real edge: surface.contentInset

    function dropTone(t) {
        return t === "bad" ? Theme.coral : t === "sky" ? Theme.sky : t === "ok" ? Theme.text : Theme.muted
    }

    function isFilePresent(name) {
        if (presentFiles.indexOf(name) >= 0)
            return true
        if (missingFiles.length > 0)
            return missingFiles.indexOf(name) < 0
        return allFilesReceived
    }

    WidePane {
        id: surface
        contentBottom: Math.max(qr.y + qr.height, details.y + details.height)
    }

    PaneHeading {
        pane: surface
        objectName: "lanDropHeading"
        text: drop.authMode === "retroachievements" ? "Link RetroAchievements"
              : drop.authMode === "gog" ? "Link GOG.com"
              : drop.targeted ? "Drop game files"
              : "Drop from Phone / PC"
    }

    Text {
        x: drop.edge
        y: 222 * drop.u
        width: drop.width - 2 * drop.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: drop.authMode === "retroachievements"
              ? "Sign in on your phone to track achievements and earn unlock banners on this profile."
              : drop.authMode === "gog"
                ? "Sign in on your phone to connect your GOG.com library and install native classics."
                : drop.targeted
                  ? ("For: " + (drop.info.target_name || drop.info.target_game_id))
                  : "Send ROMs, .cmx cartridges, .tic, .love, .pck, .swf, or HTML5 .zip files over local Wi-Fi."
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * drop.u
    }

    QrCode {
        id: qr
        objectName: "lanDropQr"
        x: drop.edge
        y: 288 * drop.u
        width: 420 * drop.u
        height: 420 * drop.u
        qrData: drop.info.qr || ({})
    }

    Rectangle {
        visible: !qr.visible
        x: qr.x
        y: qr.y
        width: qr.width
        height: qr.height
        radius: 18 * drop.u
        color: Theme.raised
        Text {
            anchors.centerIn: parent
            width: parent.width - 48 * drop.u
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: drop.starting ? "Starting local receiver..."
                  : (drop.info.error || "") !== "" ? drop.info.error
                  : "Receiver paused.\nPress A to restart."
            color: (drop.info.error || "") !== "" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * drop.u
        }
    }

    Column {
        id: details
        objectName: "lanDropDetails"
        x: drop.edge + 480 * drop.u
        y: 288 * drop.u
        width: drop.width - x - drop.edge
        spacing: 14 * drop.u

        Text {
            objectName: "lanDropState"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.starting ? "Starting local companion..."
                  : (drop.info.error || "") !== "" ? drop.info.error
                  : drop.allFilesReceived
                    ? "All required game files received! Press Back to play."
                  : drop.activeServer
                    ? (drop.authMode === "retroachievements"
                       ? "Scan the QR code on your phone to enter your RetroAchievements username and Web API key."
                       : drop.authMode === "gog"
                         ? "Scan the QR code on your phone, sign in to GOG.com, and submit the redirect link."
                         : drop.targeted
                           ? "Scan the QR code to upload the required game files from your phone or computer."
                           : "Scan the QR code with your phone or open this address in any browser on your network.")
                    : "LAN Drop paused after inactivity. Press A to restart."
            color: (drop.info.error || "") !== "" ? Theme.coral
                   : drop.allFilesReceived ? Theme.accent
                   : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * drop.u
        }

        Text {
            visible: (drop.info.url || "") !== ""
            objectName: "lanDropUrl"
            width: parent.width
            maximumLineCount: 2
            wrapMode: Text.WrapAnywhere
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.info.url || ""
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 30 * drop.u
        }

        Text {
            visible: drop.authFlow && drop.activeServer
            objectName: "lanDropAuthHint"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.authMode === "retroachievements"
                  ? "Find your Web API key at retroachievements.org/settings. This screen closes automatically once linked."
                  : "This screen closes automatically once your GOG.com account is linked."
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 25 * drop.u
        }

        Text {
            visible: drop.targeted && (drop.info.byod_instructions || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.info.byod_instructions || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 24 * drop.u
        }

        Column {
            visible: drop.targeted && drop.requiredFiles.length > 0
            objectName: "lanDropRequiredList"
            width: parent.width
            spacing: 6 * drop.u

            Text {
                objectName: "lanDropRequiredHeading"
                textFormat: Text.PlainText
                text: drop.allFilesReceived
                      ? ("All required files received (" + drop.requiredFiles.length + "/" + drop.requiredFiles.length + "):")
                      : (drop.missingFiles.length > 0
                         ? ("Required files (" + drop.missingFiles.length + " remaining):")
                         : "Required files:")
                color: drop.allFilesReceived ? Theme.accent : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 22 * drop.u
            }

            Repeater {
                model: drop.visibleRequired
                delegate: Rectangle {
                    required property string modelData
                    readonly property bool received: drop.isFilePresent(modelData)
                    width: parent.width
                    height: 36 * drop.u
                    radius: 10 * drop.u
                    color: Theme.raised
                    Text {
                        x: 16 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 150 * drop.u
                        elide: Text.ElideMiddle
                        textFormat: Text.PlainText
                        text: (parent.received ? "✓  " : "•  ") + modelData
                        color: parent.received ? Theme.muted : Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 22 * drop.u
                    }
                    Text {
                        anchors.right: parent.right
                        anchors.rightMargin: 16 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: parent.received ? "Received" : "Needed"
                        color: parent.received ? Theme.accent : Theme.sky
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 20 * drop.u
                    }
                }
            }

            Text {
                objectName: "lanDropMoreRequired"
                visible: drop.hiddenRequiredCount > 0
                textFormat: Text.PlainText
                text: "+" + drop.hiddenRequiredCount + " more required file" + (drop.hiddenRequiredCount === 1 ? "" : "s")
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 21 * drop.u
            }
        }

        Column {
            visible: !drop.authFlow && drop.drops.length > 0
            objectName: "lanDropList"
            width: parent.width
            spacing: 8 * drop.u

            Text {
                textFormat: Text.PlainText
                text: "Received files:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 22 * drop.u
            }

            Repeater {
                model: drop.visibleDrops
                delegate: Rectangle {
                    required property var modelData
                    objectName: "lanDropRow"
                    width: parent.width
                    height: 46 * drop.u
                    radius: 12 * drop.u
                    color: Theme.raised

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 18 * drop.u
                        anchors.right: dropMeta.left
                        anchors.rightMargin: 14 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: modelData.title || modelData.filename || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 24 * drop.u
                    }

                    Row {
                        id: dropMeta
                        anchors.right: parent.right
                        anchors.rightMargin: 18 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 10 * drop.u

                        Rectangle {
                            visible: (modelData.badge || "") !== ""
                            height: 30 * drop.u
                            width: badgeLabel.implicitWidth + 20 * drop.u
                            radius: 15 * drop.u
                            color: Theme.ground
                            Text {
                                id: badgeLabel
                                anchors.centerIn: parent
                                textFormat: Text.PlainText
                                text: modelData.badge || ""
                                color: Theme.muted
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 19 * drop.u
                            }
                        }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, 420 * drop.u)
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: modelData.status || ""
                            color: drop.dropTone(modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 22 * drop.u
                        }
                    }
                }
            }

            Text {
                objectName: "lanDropMoreDrops"
                visible: drop.hiddenDropsCount > 0
                textFormat: Text.PlainText
                text: "+" + drop.hiddenDropsCount + " more"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 21 * drop.u
            }
        }
    }
}
