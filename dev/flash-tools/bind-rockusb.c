// Bind Microsoft's inbox winusb.inf to one unbound RK3588 USB device.
// https://learn.microsoft.com/windows-hardware/drivers/usbcon/winusb-installation
#define WIN32_LEAN_AND_MEAN
#define _UNICODE
#include <windows.h>
#include <cfgmgr32.h>
#include <setupapi.h>
#include <newdev.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

static const wchar_t rock_prefix[] = L"USB\\VID_2207&PID_350B\\";
static const wchar_t interface_guid[] = L"{5CE158B2-B489-42AD-B440-81DC2699AE83}\0";

static BOOL fail_with(DWORD error)
{
    SetLastError(error);
    return FALSE;
}

static BOOL select_inbox_driver(HDEVINFO set)
{
    // With no setup class attached to the set, its global class-driver list
    // can enumerate winusb.inf even when the target is in class Unknown.
    SP_DEVINSTALL_PARAMS_W params = {.cbSize = sizeof(params)};
    if (!SetupDiGetDeviceInstallParamsW(set, NULL, &params))
        return FALSE;
    const wchar_t suffix[] = L"\\INF\\winusb.inf";
    UINT length = GetWindowsDirectoryW(params.DriverPath, MAX_PATH);
    if (!length) return FALSE;
    if (length > MAX_PATH - ARRAYSIZE(suffix))
        return fail_with(ERROR_INSUFFICIENT_BUFFER);
    wcscat(params.DriverPath, suffix);
    params.Flags |= DI_ENUMSINGLEINF;
    params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS;
    if (!SetupDiSetDeviceInstallParamsW(set, NULL, &params)
        || !SetupDiBuildDriverInfoList(set, NULL, SPDIT_CLASSDRIVER))
        return FALSE;

    SP_DRVINFO_DATA_W driver = {.cbSize = sizeof(driver)};
    for (DWORD i = 0; SetupDiEnumDriverInfoW(set, NULL, SPDIT_CLASSDRIVER, i, &driver); i++) {
        DWORD bytes = 0;
        if (SetupDiGetDriverInfoDetailW(set, NULL, &driver, NULL, 0, &bytes)
            || GetLastError() != ERROR_INSUFFICIENT_BUFFER)
            return FALSE;
        if (bytes < sizeof(SP_DRVINFO_DETAIL_DATA_W) || bytes > (1 << 20))
            return fail_with(ERROR_INVALID_DATA);
        SP_DRVINFO_DETAIL_DATA_W *detail = calloc(1, bytes);
        if (!detail) return fail_with(ERROR_OUTOFMEMORY);
        detail->cbSize = sizeof(*detail);
        BOOL got_detail = SetupDiGetDriverInfoDetailW(set, NULL, &driver, detail, bytes, NULL);
        DWORD error = got_detail ? ERROR_SUCCESS : GetLastError();
        BOOL match = got_detail && (!_wcsicmp(detail->SectionName, L"WINUSB")
                                    || !_wcsnicmp(detail->SectionName, L"WINUSB.NT", 9));
        free(detail);
        if (!got_detail) return fail_with(error);
        if (match) return SetupDiSetSelectedDriverW(set, NULL, &driver);
    }
    return FALSE;
}

static BOOL is_unbound(HDEVINFO set, SP_DEVINFO_DATA *device)
{
    wchar_t service[256] = {0};
    if (SetupDiGetDeviceRegistryPropertyW(set, device, SPDRP_SERVICE, NULL,
                                          (BYTE *)service, sizeof(service), NULL)) {
        if (service[0]) return fail_with(ERROR_DEVICE_IN_USE);
    } else if (GetLastError() != ERROR_INVALID_DATA) {
        return FALSE;
    }
    ULONG status, problem;
    CONFIGRET result = CM_Get_DevNode_Status(&status, &problem, device->DevInst, 0);
    if (result != CR_SUCCESS)
        return fail_with(CM_MapCrToWin32Err(result, ERROR_DEVICE_NOT_CONNECTED));
    return (status & DN_STARTED) ? fail_with(ERROR_DEVICE_IN_USE) : TRUE;
}

static BOOL find_unbound(HDEVINFO set, const wchar_t *location, wchar_t target[MAX_DEVICE_ID_LEN])
{
    SP_DEVINFO_DATA device = {.cbSize = sizeof(device)};
    BOOL found = FALSE;
    for (DWORD i = 0; SetupDiEnumDeviceInfo(set, i, &device); i++) {
        wchar_t id[MAX_DEVICE_ID_LEN];
        if (!SetupDiGetDeviceInstanceIdW(set, &device, id, ARRAYSIZE(id), NULL))
            return FALSE;
        if (_wcsnicmp(id, rock_prefix, ARRAYSIZE(rock_prefix) - 1) != 0)
            continue;
        if (found) return fail_with(ERROR_DUP_NAME);
        wchar_t ports[2048] = {0};
        DWORD type;
        if (!SetupDiGetDeviceRegistryPropertyW(set, &device, SPDRP_LOCATION_PATHS, &type,
                                               (BYTE *)ports, sizeof(ports) - sizeof(wchar_t), NULL))
            return FALSE;
        if (type != REG_MULTI_SZ || _wcsicmp(ports, location))
            return fail_with(ERROR_DEVICE_NOT_CONNECTED);
        if (!is_unbound(set, &device)) return FALSE;
        wcscpy(target, id);
        found = TRUE;
    }
    if (GetLastError() != ERROR_NO_MORE_ITEMS) return FALSE;
    return found ? TRUE : fail_with(ERROR_NOT_FOUND);
}

typedef BOOL (WINAPI *InstallDeviceFn)(HWND, HDEVINFO, PSP_DEVINFO_DATA, PSP_DRVINFO_DATA_W, DWORD, PBOOL);

static InstallDeviceFn system_installer(void)
{
    HMODULE newdev = LoadLibraryExW(L"newdev.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    return newdev ? (InstallDeviceFn)GetProcAddress(newdev, "DiInstallDevice") : NULL;
}

static BOOL bind_device(HDEVINFO set, const wchar_t *id, InstallDeviceFn install_device)
{
    SP_DEVINFO_DATA device = {.cbSize = sizeof(device)};
    SP_DRVINFO_DATA_W driver = {.cbSize = sizeof(driver)};
    // Reopen the same instance with the global model inherited into its own
    // driver list. SetupAPI assigns the driver's class when we select it.
    if (!select_inbox_driver(set)
        || !SetupDiOpenDeviceInfoW(set, id, NULL, DIOD_INHERIT_CLASSDRVS, &device)
        || !SetupDiGetSelectedDriverW(set, &device, &driver)
        || !is_unbound(set, &device)
        || !SetupDiSetSelectedDriverW(set, &device, &driver))
        return FALSE;

    HKEY key = SetupDiCreateDevRegKeyW(set, &device, DICS_FLAG_GLOBAL, 0, DIREG_DEV, NULL, NULL);
    if (key == INVALID_HANDLE_VALUE) return FALSE;
    DWORD type, len;
    BOOL added_guid = FALSE, reboot = FALSE;
    LONG error = RegQueryValueExW(key, L"DeviceInterfaceGUIDs", NULL, &type, NULL, &len);
    if (error == ERROR_FILE_NOT_FOUND) {
        error = RegSetValueExW(key, L"DeviceInterfaceGUIDs", 0, REG_MULTI_SZ,
                               (const BYTE *)interface_guid, sizeof(interface_guid));
        added_guid = error == ERROR_SUCCESS;
    } else if (error == ERROR_SUCCESS && (type != REG_MULTI_SZ || len < sizeof(interface_guid))) {
        error = ERROR_INVALID_DATA;
    }
    if (error == ERROR_SUCCESS && !install_device(NULL, set, &device, &driver, DIIDFLAG_NOFINISHINSTALLUI, &reboot)) {
        error = GetLastError();
        if (added_guid) RegDeleteValueW(key, L"DeviceInterfaceGUIDs");
    }
    RegCloseKey(key);
    if (error != ERROR_SUCCESS) return fail_with(error);
    if (reboot)
        fwprintf(stderr, L"Windows requested a restart. Reconnect the ROCK 5C and retry.\n");
    return TRUE;
}

int wmain(int argc, wchar_t **argv)
{
    if (argc == 2 && wcscmp(argv[1], L"--check-driver") == 0) {
        HDEVINFO set = SetupDiCreateDeviceInfoList(NULL, NULL);
        if (set == INVALID_HANDLE_VALUE) return 1;
        BOOL found = select_inbox_driver(set);
        if (!found) fwprintf(stderr, L"Could not select Microsoft's inbox WinUSB model (%lu).\n", GetLastError());
        SetupDiDestroyDeviceInfoList(set);
        return found ? 0 : 1;
    }
    if (argc != 3 || wcscmp(argv[1], L"--location") || !argv[2][0]) return 2;
    HDEVINFO set = SetupDiGetClassDevsW(NULL, L"USB", NULL, DIGCF_PRESENT | DIGCF_ALLCLASSES);
    if (set == INVALID_HANDLE_VALUE) return 1;
    wchar_t id[MAX_DEVICE_ID_LEN];
    InstallDeviceFn install_device = system_installer();
    BOOL ok = install_device && find_unbound(set, argv[2], id) && bind_device(set, id, install_device);
    if (!ok) fwprintf(stderr, L"Could not bind WinUSB to the unbound ROCK 5C on its selected USB port (%lu).\n", GetLastError());
    SetupDiDestroyDeviceInfoList(set);
    return ok ? 0 : 1;
}
