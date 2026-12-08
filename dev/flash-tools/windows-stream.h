// rpiboot needs a seekable, read-only FILE for blobs inside bootfiles.bin.
// UCRT lacks fmemopen. Keep its temporary copy in the user's temp directory
// and let the kernel delete it on close, including on process termination.
#include <windows.h>
#include <fcntl.h>
#include <io.h>

static FILE *fmemopen(void *data, size_t length, const char *mode)
{
    WCHAR dir[MAX_PATH], path[MAX_PATH];
    DWORD size = GetTempPathW(MAX_PATH, dir);
    if (!size || size >= MAX_PATH || !GetTempFileNameW(dir, L"rpi", 0, path))
        return NULL;
    HANDLE handle = CreateFileW(path, GENERIC_READ | GENERIC_WRITE | DELETE, 0, NULL,
                                OPEN_EXISTING, FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, NULL);
    if (handle == INVALID_HANDLE_VALUE) {
        DeleteFileW(path);
        return NULL;
    }
    int fd = _open_osfhandle((intptr_t)handle, _O_RDWR | _O_BINARY);
    if (fd == -1) {
        CloseHandle(handle);
        return NULL;
    }
    FILE *file = _fdopen(fd, "w+b");
    if (!file) {
        _close(fd);
        return NULL;
    }
    if (fwrite(data, 1, length, file) != length || fseek(file, 0, SEEK_SET)) {
        fclose(file);
        return NULL;
    }
    (void)mode;
    return file;
}
