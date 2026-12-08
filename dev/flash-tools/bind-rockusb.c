// Bind the Windows-supplied, signed winusb.inf to one unbound RK3588 USB
// device. This is Device Manager's "Let me pick > WinUsb Device" procedure.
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
static const wchar_t usb_class[] = L"{88BAE032-5A81-49F0-BC3D-A4FF138216D6}";
static const GUID class_guid = {0x88bae032,0x5a81,0x49f0,{0xbc,0x3d,0xa4,0xff,0x13,0x82,0x16,0xd6}};
static const wchar_t interface_guid[] = L"{5CE158B2-B489-42AD-B440-81DC2699AE83}\0";

static BOOL inbox_driver(HDEVINFO set, PSP_DEVINFO_DATA device, PSP_DRVINFO_DATA_W driver)
{
    SP_DEVINSTALL_PARAMS_W params = {.cbSize = sizeof(params)};
    if (!SetupDiGetDeviceInstallParamsW(set, device, &params))
        return FALSE;
    const wchar_t suffix[] = L"\\INF\\winusb.inf";
    UINT length = GetWindowsDirectoryW(params.DriverPath, MAX_PATH);
    if (!length || length >= MAX_PATH - ARRAYSIZE(suffix))
        return FALSE;
    wcscat(params.DriverPath, suffix);
    params.Flags |= DI_ENUMSINGLEINF | DI_NOWRITE_IDS;
    params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS;
    if (!SetupDiSetDeviceInstallParamsW(set, device, &params)
        || !SetupDiBuildDriverInfoList(set, device, SPDIT_CLASSDRIVER))
        return FALSE;
    for (DWORD i = 0; SetupDiEnumDriverInfoW(set, device, SPDIT_CLASSDRIVER, i, driver); i++) {
        DWORD bytes = 0;
        SetupDiGetDriverInfoDetailW(set, device, driver, NULL, 0, &bytes);
        if (bytes < sizeof(SP_DRVINFO_DETAIL_DATA_W) || bytes > (1 << 20))
            return FALSE;
        SP_DRVINFO_DETAIL_DATA_W *detail = calloc(1, bytes);
        if (!detail) return FALSE;
        detail->cbSize = sizeof(*detail);
        BOOL match = SetupDiGetDriverInfoDetailW(set, device, driver, detail, bytes, NULL)
            && (!_wcsicmp(detail->SectionName, L"WINUSB") || !_wcsnicmp(detail->SectionName, L"WINUSB.NT", 9));
        free(detail);
        if (match) return TRUE;
    }
    return FALSE;
}

static BOOL is_unbound(HDEVINFO set, SP_DEVINFO_DATA *device)
{
    wchar_t service[256] = {0};
    BOOL present = SetupDiGetDeviceRegistryPropertyW(set, device, SPDRP_SERVICE, NULL,
                          (BYTE *)service, sizeof(service), NULL);
    if (present ? service[0] != 0 : GetLastError() != ERROR_INVALID_DATA)
        return FALSE;
    ULONG status, problem;
    return CM_Get_DevNode_Status(&status, &problem, device->DevInst, 0) == CR_SUCCESS
        && !(status & DN_STARTED);
}

static BOOL find_unbound(HDEVINFO set, const wchar_t *location, SP_DEVINFO_DATA *target)
{
    SP_DEVINFO_DATA device = {.cbSize = sizeof(device)};
    int count = 0;
    for (DWORD i = 0; SetupDiEnumDeviceInfo(set, i, &device); i++) {
        wchar_t id[MAX_DEVICE_ID_LEN];
        if (!SetupDiGetDeviceInstanceIdW(set, &device, id, ARRAYSIZE(id), NULL))
            return FALSE;
        if (_wcsnicmp(id, rock_prefix, ARRAYSIZE(rock_prefix) - 1) != 0)
            continue;
        wchar_t ports[2048] = {0};
        DWORD type;
        if (++count != 1 || !SetupDiGetDeviceRegistryPropertyW(set, &device, SPDRP_LOCATION_PATHS,
                &type, (BYTE *)ports, sizeof(ports) - sizeof(wchar_t), NULL)
                || type != REG_MULTI_SZ || _wcsicmp(ports, location) || !is_unbound(set, &device))
            return FALSE;
        *target = device;
    }
    return GetLastError() == ERROR_NO_MORE_ITEMS && count == 1;
}

typedef BOOL (WINAPI *InstallDeviceFn)(HWND, HDEVINFO, PSP_DEVINFO_DATA, PSP_DRVINFO_DATA_W, DWORD, PBOOL);

static BOOL bind_device(HDEVINFO set, SP_DEVINFO_DATA *device, InstallDeviceFn install_device)
{
    wchar_t previous_class[64];
    DWORD size = 0;
    if (!SetupDiGetDeviceRegistryPropertyW(set, device, SPDRP_CLASSGUID, NULL, (BYTE *)previous_class,
                                           sizeof(previous_class), &size)) {
        if (GetLastError() != ERROR_INVALID_DATA) return FALSE;
        size = 0;
    }
    // An unbound device can be in class Unknown. Its class list must include
    // USBDevice's model for DiInstallDevice to select the inbox driver.
    if (!SetupDiSetDeviceRegistryPropertyW(set, device, SPDRP_CLASSGUID,
                                           (const BYTE *)usb_class, sizeof(usb_class)))
        return FALSE;
    BOOL installed = FALSE, added_guid = FALSE, reboot = FALSE;
    HKEY key = INVALID_HANDLE_VALUE;
    SP_DRVINFO_DATA_W driver = {.cbSize = sizeof(driver)};
    if (!inbox_driver(set, device, &driver)
        || !SetupDiSetSelectedDriverW(set, device, &driver)
        || !is_unbound(set, device))
        goto done;
    key = SetupDiCreateDevRegKeyW(set, device, DICS_FLAG_GLOBAL, 0, DIREG_DEV, NULL, NULL);
    if (key == INVALID_HANDLE_VALUE) goto done;
    DWORD type, len;
    LONG err = RegQueryValueExW(key, L"DeviceInterfaceGUIDs", NULL, &type, NULL, &len);
    if (err == ERROR_FILE_NOT_FOUND) {
        if (RegSetValueExW(key, L"DeviceInterfaceGUIDs", 0, REG_MULTI_SZ,
                           (const BYTE *)interface_guid, sizeof(interface_guid)) != ERROR_SUCCESS)
            goto done;
        added_guid = TRUE;
    } else if (err != ERROR_SUCCESS || type != REG_MULTI_SZ || len < sizeof(interface_guid)) {
        goto done;
    }
    installed = install_device(NULL, set, device, &driver, DIIDFLAG_NOFINISHINSTALLUI, &reboot);
done:
    if (!installed) {
        if (added_guid) RegDeleteValueW(key, L"DeviceInterfaceGUIDs");
        SetupDiSetDeviceRegistryPropertyW(set, device, SPDRP_CLASSGUID,
                                           size ? (BYTE *)previous_class : NULL, size);
    }
    if (key != INVALID_HANDLE_VALUE) RegCloseKey(key);
    if (installed && reboot)
        fwprintf(stderr, L"Windows requested a restart. Reconnect the ROCK 5C and retry.\n");
    return installed;
}

int wmain(int argc, wchar_t **argv)
{
    if (argc == 2 && wcscmp(argv[1], L"--check-driver") == 0) {
        HDEVINFO set = SetupDiCreateDeviceInfoList(&class_guid, NULL);
        if (set == INVALID_HANDLE_VALUE) return 1;
        SP_DRVINFO_DATA_W driver = {.cbSize = sizeof(driver)};
        BOOL found = inbox_driver(set, NULL, &driver);
        SetupDiDestroyDeviceInfoList(set);
        return found ? 0 : 1;
    }
    if (argc != 3 || wcscmp(argv[1], L"--location") || !argv[2][0]) return 2;
    HDEVINFO set = SetupDiGetClassDevsW(NULL, L"USB", NULL, DIGCF_PRESENT | DIGCF_ALLCLASSES);
    if (set == INVALID_HANDLE_VALUE) return 1;
    SP_DEVINFO_DATA target = {.cbSize = sizeof(target)};
    HMODULE newdev = LoadLibraryExW(L"newdev.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    InstallDeviceFn install_device = newdev ? (InstallDeviceFn)GetProcAddress(newdev, "DiInstallDevice") : NULL;
    BOOL ok = install_device && find_unbound(set, argv[2], &target) && bind_device(set, &target, install_device);
    if (!ok) fwprintf(stderr, L"Could not bind WinUSB to the unbound ROCK 5C on its selected USB port (%lu).\n", GetLastError());
    SetupDiDestroyDeviceInfoList(set);
    return ok ? 0 : 1;
}
