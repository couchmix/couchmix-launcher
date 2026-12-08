// CI-only integration test. The shipped helper can address only RK3588 USB
// devices. Exercise its same driver selection and installation on an isolated
// root-enumerated devnode so the test cannot select any real USB peripheral.
#define wmain rockusb_cli_main
#include "bind-rockusb.c"
#undef wmain

int wmain(void)
{
    const GUID unknown = {0x4d36e97e,0xe325,0x11ce,{0xbf,0xc1,0x08,0x00,0x2b,0xe1,0x03,0x18}};
    const wchar_t hardware[] = L"ROOT\\CouchmixWinUsbSmoke\0";
    wchar_t id[MAX_DEVICE_ID_LEN], service[256], guid[64];
    SP_DEVINFO_DATA device = {.cbSize = sizeof(device)};
    BOOL registered = FALSE, success = FALSE;
    const wchar_t *stage = L"create device set";
    SetupSetNonInteractiveMode(TRUE);
    HDEVINFO set = SetupDiCreateDeviceInfoList(NULL, NULL);
    if (set == INVALID_HANDLE_VALUE) goto done;

    stage = L"create disposable Unknown-class devnode";
    if (!SetupDiCreateDeviceInfoW(set, L"CouchmixWinUsbSmoke", &unknown, L"Couchmix WinUSB CI device",
                                  NULL, DICD_GENERATE_ID, &device)
        || !SetupDiSetDeviceRegistryPropertyW(set, &device, SPDRP_HARDWAREID,
                                              (const BYTE *)hardware, sizeof(hardware))
        || !SetupDiCallClassInstaller(DIF_REGISTERDEVICE, set, &device))
        goto done;
    registered = TRUE;
    stage = L"locate the CI devnode";
    if (!SetupDiGetDeviceInstanceIdW(set, &device, id, ARRAYSIZE(id), NULL)) goto done;
    wprintf(L"Binding winusb.inf to disposable %ls\n", id);
    stage = L"install inbox driver";
    InstallDeviceFn install_device = system_installer();
    if (!install_device || !bind_device(set, id, install_device)) goto done;

    // A root-enumerated device has no USB bus underneath WinUSB. Windows can
    // still install and select the driver, which is what the helper must do.
    stage = L"verify assigned WinUSB service";
    if (!SetupDiGetDeviceRegistryPropertyW(set, &device, SPDRP_SERVICE, NULL,
                                           (BYTE *)service, sizeof(service), NULL)) goto done;
    if (_wcsicmp(service, L"WinUSB")) {
        SetLastError(ERROR_INVALID_DATA);
        goto done;
    }
    stage = L"verify USB device interface GUID";
    HKEY key = SetupDiOpenDevRegKey(set, &device, DICS_FLAG_GLOBAL, 0, DIREG_DEV, KEY_QUERY_VALUE);
    if (key == INVALID_HANDLE_VALUE) goto done;
    DWORD size = sizeof(guid);
    LONG error = RegGetValueW(key, NULL, L"DeviceInterfaceGUIDs", RRF_RT_REG_MULTI_SZ, NULL, guid, &size);
    RegCloseKey(key);
    if (error != ERROR_SUCCESS || size != sizeof(interface_guid) || memcmp(guid, interface_guid, size)) {
        SetLastError(error == ERROR_SUCCESS ? ERROR_INVALID_DATA : error);
        goto done;
    }
    success = TRUE;
done:
    if (!success) fwprintf(stderr, L"WinUSB test failed at %ls (0x%08lx).\n", stage, GetLastError());
    if (registered && !SetupDiCallClassInstaller(DIF_REMOVE, set, &device)) {
        fwprintf(stderr, L"Could not remove disposable devnode (0x%08lx).\n", GetLastError());
        success = FALSE;
    }
    if (set != INVALID_HANDLE_VALUE) SetupDiDestroyDeviceInfoList(set);
    return success ? 0 : 1;
}
