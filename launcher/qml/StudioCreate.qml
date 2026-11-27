// Controller-native AI Create & Mix It Up wizard, live build progress, the
// one-time AI account linking QR, and Google Antigravity's TV sign-in (its
// install progress, then Google's link as a QR) — built on the shared
// frosted-glass WidePane.
import QtQuick

Fader {
    id: studio
    readonly property real u: root.u
    readonly property var info: backend.studio || ({})
    readonly property string viewKind: info.viewKind || "wizard"
    readonly property bool isWizard: viewKind === "wizard"
    readonly property bool isBuilding: viewKind === "building"
    readonly property bool isQr: viewKind === "qr"
    readonly property bool isSignin: viewKind === "signin"
    readonly property bool activeServer: info.active === true
    readonly property bool starting: info.starting === true
    readonly property var job: info.job || ({})
    readonly property var steps: info.steps || []
    readonly property var options: info.options || []
    readonly property int cols: Math.max(1, info.columns || 3)
    readonly property real edge: surface.contentInset
    readonly property real innerW: studio.width - 2 * edge

    function stepColor(s) {
        return s === "bad" ? Theme.coral : s === "active" ? Theme.accent
             : s === "done" ? Theme.text : Theme.muted
    }

    WidePane {
        id: surface
        contentBottom: studio.height - 84 * studio.u
    }

    // ── Header (shared across all 3 views) ──
    PaneHeading {
        pane: surface
        objectName: "studioHeading"
        text: studio.info.heading || "Make a game"
    }

    Text {
        x: studio.edge
        y: 220 * studio.u
        width: studio.innerW - 280 * studio.u
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: studio.info.subtitle || ""
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 26 * studio.u
    }

    // Step trail pills on the top right of the glass pane (wizard mode)
    Row {
        visible: studio.isWizard && (studio.info.trail || []).length > 0
        objectName: "studioTrail"
        anchors.right: parent.right
        anchors.rightMargin: studio.edge
        y: 162 * studio.u
        spacing: 10 * studio.u
        Repeater {
            model: studio.info.trail || []
            delegate: Rectangle {
                required property var modelData
                height: 40 * studio.u
                width: trailText.implicitWidth + 28 * studio.u
                radius: 20 * studio.u
                color: modelData.state === "active" ? Theme.accent
                     : modelData.state === "done" ? Theme.glassRow : Theme.raised
                Text {
                    id: trailText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: modelData.label || ""
                    color: modelData.state === "active" ? Theme.onAccent
                         : modelData.state === "done" ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 20 * studio.u
                }
            }
        }
    }

    // ── 1. CONTROLLER-NATIVE DYNAMIC OPTIONS WIZARD ──
    Item {
        visible: studio.isWizard
        objectName: "studioWizard"
        x: studio.edge
        y: 268 * studio.u
        width: studio.innerW
        height: surface.contentBottom - y

        // Selected summary chips + player pill
        Row {
            id: chipRow
            visible: (studio.info.chips || []).length > 0 || studio.info.showPlayers === true
            spacing: 10 * studio.u
            height: 40 * studio.u
            Repeater {
                model: studio.info.chips || []
                delegate: Rectangle {
                    required property var modelData
                    height: 36 * studio.u
                    width: chipLabel.implicitWidth + 24 * studio.u
                    radius: 18 * studio.u
                    color: Theme.glassRow
                    Text {
                        id: chipLabel
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: String(modelData)
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 19 * studio.u
                    }
                }
            }
            Rectangle {
                visible: studio.info.showPlayers === true
                objectName: "studioPlayersPill"
                height: 36 * studio.u
                width: playersLbl.implicitWidth + 26 * studio.u
                radius: 18 * studio.u
                color: Theme.raised
                Text {
                    id: playersLbl
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: (studio.info.players || 2) + " Players (X)"
                    color: Theme.accent
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 19 * studio.u
                }
            }
        }

        // Loading / error placeholder while fast remote model generates fresh options
        Rectangle {
            visible: studio.info.loading === true || (studio.options.length === 0 && (studio.info.error || "") !== "")
            objectName: "studioLoading"
            y: chipRow.visible ? 56 * studio.u : 8 * studio.u
            width: parent.width
            height: 420 * studio.u
            radius: 20 * studio.u
            color: Theme.raised
            Column {
                anchors.centerIn: parent
                spacing: 16 * studio.u
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    textFormat: Text.PlainText
                    text: studio.info.loading === true ? "Thinking of fresh game ideas..."
                          : (studio.info.error || "Press A to try again.")
                    color: (studio.info.error || "") !== "" ? Theme.coral : Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 32 * studio.u
                }
                Text {
                    visible: studio.info.loading === true
                    anchors.horizontalCenter: parent.horizontalCenter
                    textFormat: Text.PlainText
                    text: "Generating options tailored to your picks"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 22 * studio.u
                }
            }
        }

        // 2x3 (or 1x3) frosted-glass option cards
        Grid {
            id: cardGrid
            objectName: "studioOptionsGrid"
            visible: studio.info.loading !== true && studio.options.length > 0
            y: chipRow.visible ? 56 * studio.u : 8 * studio.u
            columns: studio.cols
            columnSpacing: 22 * studio.u
            rowSpacing: 20 * studio.u
            readonly property real cardW: (parent.width - (columns - 1) * columnSpacing) / columns
            readonly property real cardH: studio.options.length <= 3 ? 340 * studio.u : 210 * studio.u

            Repeater {
                model: studio.options
                delegate: Ringed {
                    required property var modelData
                    required property int index
                    objectName: "studioOptionCard"
                    width: cardGrid.cardW
                    height: cardGrid.cardH
                    radius: 20 * studio.u
                    focused: modelData.focused === true
                    fill: focused ? Theme.focusTint
                        : modelData.selected === true ? Theme.raised : Theme.glassRow

                    // Top row: tag pill + checkmark badge if selected
                    Rectangle {
                        visible: (parent.modelData.tag || "") !== ""
                        x: 22 * studio.u
                        y: 18 * studio.u
                        height: 30 * studio.u
                        width: tagTxt.implicitWidth + 20 * studio.u
                        radius: 15 * studio.u
                        color: parent.focused ? Theme.accent : Theme.raised
                        Text {
                            id: tagTxt
                            anchors.centerIn: parent
                            textFormat: Text.PlainText
                            text: parent.parent.modelData.tag || ""
                            color: parent.parent.focused ? Theme.onAccent : Theme.muted
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 17 * studio.u
                        }
                    }

                    Rectangle {
                        visible: parent.modelData.selected === true
                        anchors.right: parent.right
                        anchors.rightMargin: 18 * studio.u
                        y: 18 * studio.u
                        height: 32 * studio.u
                        width: pickedLbl.implicitWidth + 22 * studio.u
                        radius: 16 * studio.u
                        color: Theme.accent
                        Text {
                            id: pickedLbl
                            anchors.centerIn: parent
                            textFormat: Text.PlainText
                            text: "Picked"
                            color: Theme.onAccent
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 17 * studio.u
                        }
                    }

                    Column {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.margins: 22 * studio.u
                        spacing: 8 * studio.u
                        Text {
                            width: parent.width
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: parent.parent.modelData.title || ""
                            color: parent.parent.labelColor
                            font.family: Theme.sans
                            font.weight: Theme.bold
                            font.pixelSize: 28 * studio.u
                        }
                        Text {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            maximumLineCount: studio.options.length <= 3 ? 4 : 2
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: parent.parent.modelData.subtitle || ""
                            color: parent.parent.focused ? parent.parent.labelColor : Theme.muted
                            opacity: parent.parent.focused ? 0.88 : 1.0
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 21 * studio.u
                        }
                    }
                }
            }
        }

        // Bottom CTA button for multi-select steps (Continue / Build Remix)
        Ringed {
            visible: studio.info.loading !== true && (studio.info.ctaLabel || "") !== ""
            objectName: "studioCta"
            y: cardGrid.y + cardGrid.height + 24 * studio.u
            width: 380 * studio.u
            height: 68 * studio.u
            radius: 18 * studio.u
            focused: studio.info.ctaFocused === true
            fill: focused ? Theme.focusTint : Theme.glassRow
            Text {
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: studio.info.ctaLabel || ""
                color: parent.labelColor
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 25 * studio.u
            }
        }

        // Bottom controller hints bar
        Text {
            anchors.left: parent.left
            anchors.bottom: parent.bottom
            textFormat: Text.PlainText
            text: studio.info.hint || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * studio.u
        }

        // Who builds the game, and who thinks of the cards.
        Text {
            visible: text !== ""
            objectName: "studioAiLine"
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            textFormat: Text.PlainText
            text: studio.info.aiLine || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 20 * studio.u
        }
    }

    // ── 2. LIVE BUILD MILESTONES ──
    Column {
        visible: studio.isBuilding
        objectName: "studioBuilding"
        x: studio.edge
        y: 288 * studio.u
        width: studio.innerW
        spacing: 20 * studio.u

        Text {
            objectName: "studioState"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: (studio.job.title || "Your game") + " — " + (studio.job.message || "Building...")
            color: studio.job.failed === true ? Theme.coral : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * studio.u
        }

        Item {
            width: parent.width
            height: 22 * studio.u
            ProgressBar {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width
                height: 14 * studio.u
                value: studio.job.progress === undefined ? 0 : studio.job.progress
                live: studio.active && root.live && studio.job.active === true
            }
        }

        Column {
            visible: studio.steps.length > 0
            objectName: "studioSteps"
            width: parent.width
            spacing: 10 * studio.u

            Repeater {
                model: studio.steps
                delegate: Rectangle {
                    required property var modelData
                    objectName: "studioStepRow"
                    width: parent.width
                    height: 56 * studio.u
                    radius: 14 * studio.u
                    color: Theme.raised

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 22 * studio.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: modelData.label || ""
                        color: studio.stepColor(modelData.state)
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 25 * studio.u
                    }

                    Text {
                        anchors.right: parent.right
                        anchors.rightMargin: 22 * studio.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: modelData.state === "done" ? "Done"
                              : modelData.state === "active" ? "Working..."
                              : modelData.state === "bad" ? "Failed" : ""
                        color: studio.stepColor(modelData.state)
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 22 * studio.u
                    }
                }
            }
        }

        Text {
            visible: text !== ""
            objectName: "studioBuildAi"
            textFormat: Text.PlainText
            text: studio.info.aiLine || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 22 * studio.u
        }

        Text {
            textFormat: Text.PlainText
            text: studio.job.ready === true ? "Press A to play on TV  ·  B to go back"
                  : studio.job.failed === true
                    ? (studio.info.linked === true ? "Press A to adjust choices  ·  B to go back"
                       : "No AI account linked yet — press A to connect in Settings")
                  : "Press X to cancel build  ·  B to keep building in background"
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 24 * studio.u
        }
    }

    // ── 3. ONE-TIME AI ACCOUNT LINKING QR (Settings -> AI Accounts) ──
    Item {
        visible: studio.isQr
        objectName: "studioAuthQrPane"
        x: studio.edge
        y: 288 * studio.u
        width: studio.innerW
        height: 440 * studio.u

        QrCode {
            id: qr
            objectName: "studioQr"
            x: 0
            y: 0
            width: 420 * studio.u
            height: 420 * studio.u
            qrData: studio.info.qr || ({})
        }

        Rectangle {
            visible: !qr.visible
            x: 0
            y: 0
            width: qr.width
            height: qr.height
            radius: 18 * studio.u
            color: Theme.raised
            Text {
                anchors.centerIn: parent
                width: parent.width - 48 * studio.u
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: studio.starting ? "Starting one-time setup link..."
                      : (studio.info.error || "") !== "" ? studio.info.error
                      : "Setup link paused.\nPress A to restart."
                color: (studio.info.error || "") !== "" ? Theme.coral : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 26 * studio.u
            }
        }

        Column {
            x: 470 * studio.u
            y: 12 * studio.u
            width: parent.width - x
            spacing: 18 * studio.u

            Text {
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: studio.starting ? "Preparing local setup page..."
                      : studio.activeServer
                        ? "Scan once to connect Claude, OpenAI Codex, Google Antigravity, or OpenRouter. After setup, you create & mix games right from your controller."
                        : "Press A to restart the setup link."
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 28 * studio.u
            }

            Text {
                visible: (studio.info.url || "") !== ""
                objectName: "studioUrl"
                width: parent.width
                wrapMode: Text.WrapAnywhere
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: studio.info.url || ""
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 26 * studio.u
            }

            Rectangle {
                objectName: "studioAuthPill"
                width: Math.min(parent.width, authLabel.implicitWidth + 36 * studio.u)
                height: 46 * studio.u
                radius: 23 * studio.u
                color: Theme.glassRow
                Text {
                    id: authLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: studio.info.linked === true
                          ? ("Linked: " + (studio.info.providerLabel || studio.info.activeProvider || "ready"))
                          : "Not linked yet"
                    color: studio.info.linked === true ? Theme.text : Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 22 * studio.u
                }
            }
        }
    }
    // ── 4. GOOGLE ANTIGRAVITY'S TV SIGN-IN (Settings -> AI Accounts) ──
    // The QR is Google's own sign-in link, a long one: 520 px holds its
    // modules at 4 px each.
    Item {
        visible: studio.isSignin
        objectName: "studioSignin"
        x: studio.edge
        y: 268 * studio.u
        width: studio.innerW
        height: surface.contentBottom - y

        QrCode {
            id: signinQr
            objectName: "studioSigninQr"
            width: 520 * studio.u
            height: 520 * studio.u
            qrData: studio.info.qr || ({})
        }

        // No link yet (or none now): what's happening, where the QR goes.
        Rectangle {
            visible: !signinQr.visible
            objectName: "studioSigninWait"
            width: signinQr.width
            height: signinQr.height
            radius: 18 * studio.u
            color: Theme.raised
            Column {
                anchors.centerIn: parent
                width: parent.width - 64 * studio.u
                spacing: 26 * studio.u
                Icon {
                    visible: studio.info.state === "linked" || studio.info.state === "failed"
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: 72 * studio.u
                    height: width
                    path: studio.info.state === "linked" ? Theme.icons.check
                          : studio.info.state === "failed" ? Theme.icons.bad : ""
                    color: studio.info.state === "failed" ? Theme.coral : Theme.text
                    stroke: 2.2
                }
                ProgressBar {
                    visible: studio.info.busy === true
                    width: parent.width
                    height: 14 * studio.u
                    value: -1
                    live: studio.active && root.live
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: studio.info.state === "linked" ? "Ready to build"
                          : studio.info.state === "failed" ? "Press A to try again"
                          : studio.info.state === "cancelled" ? "Stopped"
                          : "Google's sign-in QR shows here"
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 26 * studio.u
                }
            }
        }

        Column {
            x: signinQr.width + 50 * studio.u
            y: 8 * studio.u
            width: parent.width - x
            spacing: 20 * studio.u

            Text {
                objectName: "studioSigninStatus"
                width: parent.width
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: studio.info.status || ""
                color: studio.info.state === "failed" ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 34 * studio.u
            }

            Text {
                visible: (studio.info.shortUrl || "") !== ""
                objectName: "studioSigninUrl"
                width: parent.width
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: studio.info.shortUrl || ""
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 26 * studio.u
            }

            Text {
                visible: text !== ""
                objectName: "studioSigninDetail"
                width: parent.width
                wrapMode: Text.Wrap
                maximumLineCount: 4
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: studio.info.detail || ""
                color: studio.info.state === "failed" ? Theme.coral : Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 27 * studio.u
                lineHeight: 1.15
            }

            // A wrong code: the sign-in waits for another.
            Row {
                visible: (studio.info.codeError || "") !== ""
                objectName: "studioSigninCodeError"
                width: parent.width
                spacing: 12 * studio.u
                Icon {
                    width: 28 * studio.u
                    height: width
                    path: Theme.icons.bad
                    color: Theme.coral
                    stroke: 2.4
                }
                Text {
                    width: parent.width - 40 * studio.u
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: studio.info.codeError || ""
                    color: Theme.coral
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 26 * studio.u
                }
            }

            Text {
                visible: text !== ""
                objectName: "studioSigninTip"
                width: parent.width
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: studio.info.tip || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 24 * studio.u
            }
        }

        Text {
            objectName: "studioSigninHint"
            anchors.left: parent.left
            anchors.bottom: parent.bottom
            textFormat: Text.PlainText
            text: studio.info.hint || ""
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 24 * studio.u
        }
    }
}
