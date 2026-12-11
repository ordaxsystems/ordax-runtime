#include <windows.h>
#include <wchar.h>
#include <stdio.h>

#define FORGE_PATH_CAP 32768

static int fail(const wchar_t *message, DWORD error) {
    fwprintf(stderr, L"Forge MCP launcher: %ls (Win32=%lu)\n", message, (unsigned long)error);
    return error ? (int)error : 1;
}

int wmain(void) {
    wchar_t executable[FORGE_PATH_CAP];
    DWORD length = GetModuleFileNameW(NULL, executable, FORGE_PATH_CAP);
    if (!length || length >= FORGE_PATH_CAP) return fail(L"cannot resolve launcher path", GetLastError());

    wchar_t *separator = wcsrchr(executable, L'\\');
    if (!separator) return fail(L"launcher path has no parent directory", ERROR_BAD_PATHNAME);
    *separator = L'\0';

    wchar_t python[FORGE_PATH_CAP];
    if (_snwprintf_s(python, FORGE_PATH_CAP, _TRUNCATE, L"%ls\\runtime\\python.exe", executable) < 0) {
        return fail(L"private Python path is too long", ERROR_INSUFFICIENT_BUFFER);
    }
    DWORD attributes = GetFileAttributesW(python);
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY)) {
        return fail(L"private Python runtime is missing", GetLastError());
    }

    wchar_t command[FORGE_PATH_CAP];
    if (_snwprintf_s(command, FORGE_PATH_CAP, _TRUNCATE,
                     L"\"%ls\" -m ordax_dev_agent.mcp_server", python) < 0) {
        return fail(L"server command is too long", ERROR_INSUFFICIENT_BUFFER);
    }

    STARTUPINFOW startup;
    PROCESS_INFORMATION process;
    ZeroMemory(&startup, sizeof(startup));
    ZeroMemory(&process, sizeof(process));
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!startup.hStdInput || !startup.hStdOutput || !startup.hStdError ||
        startup.hStdInput == INVALID_HANDLE_VALUE ||
        startup.hStdOutput == INVALID_HANDLE_VALUE ||
        startup.hStdError == INVALID_HANDLE_VALUE) {
        return fail(L"MCP stdio handles are unavailable", GetLastError());
    }

    HANDLE job = CreateJobObjectW(NULL, NULL);
    if (!job) return fail(L"cannot create launcher child job", GetLastError());
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    ZeroMemory(&limits, sizeof(limits));
    /* Kill only the stdio server on host shutdown. Runtime-launched child
       processes break away so persistent process receipts remain valid. */
    limits.BasicLimitInformation.LimitFlags =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
    if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        DWORD error = GetLastError();
        CloseHandle(job);
        return fail(L"cannot configure launcher child job", error);
    }

    if (!CreateProcessW(NULL, command, NULL, NULL, TRUE,
                        CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW | CREATE_SUSPENDED,
                        NULL, executable, &startup, &process)) {
        DWORD error = GetLastError();
        CloseHandle(job);
        return fail(L"cannot start local MCP server", error);
    }
    if (!AssignProcessToJobObject(job, process.hProcess)) {
        DWORD error = GetLastError();
        TerminateProcess(process.hProcess, error);
        WaitForSingleObject(process.hProcess, 5000);
        CloseHandle(process.hThread);
        CloseHandle(process.hProcess);
        CloseHandle(job);
        return fail(L"cannot bind local MCP server to launcher lifetime", error);
    }
    if (ResumeThread(process.hThread) == (DWORD)-1) {
        DWORD error = GetLastError();
        TerminateJobObject(job, error);
        WaitForSingleObject(process.hProcess, 5000);
        CloseHandle(process.hThread);
        CloseHandle(process.hProcess);
        CloseHandle(job);
        return fail(L"cannot resume local MCP server", error);
    }
    CloseHandle(process.hThread);

    DWORD wait = WaitForSingleObject(process.hProcess, INFINITE);
    DWORD exitCode = 1;
    if (wait == WAIT_OBJECT_0) {
        if (!GetExitCodeProcess(process.hProcess, &exitCode)) exitCode = GetLastError();
    } else {
        exitCode = GetLastError();
        TerminateJobObject(job, exitCode);
        WaitForSingleObject(process.hProcess, 5000);
    }
    CloseHandle(process.hProcess);
    CloseHandle(job);
    return (int)exitCode;
}