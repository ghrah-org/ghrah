// macOS arm64 启动入口，仅使用系统 libSystem。
extern int _NSGetExecutablePath(char *, unsigned int *);
extern char *strrchr(const char *, int);
extern int execv(const char *, char *const *);
int main(int argc, char **argv) {
    char path[4096];
    unsigned int size = sizeof path;
    if (_NSGetExecutablePath(path, &size)) return 1;
    char *p = strrchr(path, '/');
    const char script[] = "/../Resources/launch.sh";
    if (!p || (p - path) + sizeof script > sizeof path) return 2;
    for (unsigned i = 0; i < sizeof script; ++i) p[i] = script[i];
    char *args[] = {"/bin/sh", path, argc > 1 ? argv[1] : 0, 0};
    return execv(args[0], args);
}
