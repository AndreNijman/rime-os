// Gives Rime Shell its QML already compiled.
//
// Qt keeps compiled QML beside its source, but only for files it opens by path. Quickshell opens a shell through its
// own qs: addresses, which Qt never caches, so the whole shell was translated from source at every start. Qt also asks
// a list of functions for units compiled into the program itself, whatever the address. This adds one to that list. It
// answers with the files qmlcachegen made when the package was built (compile.py), and says nothing about a file it
// has no unit for, which Qt then reads from source as before.
//
// Qt loads it as a "generic" plugin, before any QML, where QT_QPA_GENERIC_PLUGINS names it. The package writes that into
// the shell's own entry files as a quickshell pragma, which the apps the shell starts do not inherit. A Qt it was not
// built for refuses it and carries on. Logging: QT_LOGGING_RULES=rime.qmlcache.debug=true
#include <QtCore/qdir.h>
#include <QtCore/qfile.h>
#include <QtCore/qhash.h>
#include <QtCore/qloggingcategory.h>
#include <QtCore/qmutex.h>
#include <QtCore/qurl.h>
#include <QtGui/qgenericplugin.h>
#include <QtQml/qqmlprivate.h>
#include <private/qv4compileddata_p.h>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {

Q_LOGGING_CATEGORY(log, "rime.qmlcache", QtWarningMsg)

struct Cache {
    QByteArray units;  // the compiled files, laid out like the shell
    QByteArray source; // the shell they were compiled from, in the store
    QByteArray shell;  // where the running shell is, which an update can point at another one
    QMutex lock;
    QHash<QString, const QQmlPrivate::CachedQmlUnit *> known;
};
Cache *cache = nullptr;

QByteArray real(const QByteArray &path)
{
    char *p = realpath(path.constData(), nullptr);
    const QByteArray r(p);
    free(p);
    return r;
}

const QQmlPrivate::CachedQmlUnit *load(const QByteArray &file)
{
    const int fd = open(file.constData(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return nullptr;
    struct stat st;
    void *data = MAP_FAILED;
    if (fstat(fd, &st) == 0 && size_t(st.st_size) > sizeof(QV4::CompiledData::Unit))
        data = mmap(nullptr, st.st_size, PROT_READ, MAP_PRIVATE | MAP_POPULATE, fd, 0);
    close(fd);
    if (data == MAP_FAILED) return nullptr;
    // Qt checks the format's version itself. The units are marked static data, so it never frees them.
    const auto *unit = static_cast<const QV4::CompiledData::Unit *>(data);
    if (unit->unitSize != quint32(st.st_size) || !(unit->flags & QV4::CompiledData::Unit::StaticData)) {
        munmap(data, st.st_size);
        return nullptr;
    }
    return new QQmlPrivate::CachedQmlUnit { unit, nullptr, nullptr };
}

const QQmlPrivate::CachedQmlUnit *find(const QUrl &url)
{
    constexpr QLatin1StringView root("@/qs/");
    if (url.scheme() != QLatin1StringView("qs")) return nullptr;
    const QString path = url.path();
    if (!path.startsWith(root)) return nullptr;
    // After an update the shell's address leads to newer files. What was compiled from the old ones is not theirs.
    if (real(cache->shell) != cache->source) return nullptr;

    QMutexLocker locked(&cache->lock);
    if (const auto it = cache->known.constFind(path); it != cache->known.constEnd()) return *it;
    const QString file = QDir::cleanPath(path.sliced(root.size()));
    const auto *unit = file.startsWith(QLatin1StringView("..")) ? nullptr
                                                               : load(cache->units + '/' + QFile::encodeName(file) + 'c');
    qCDebug(log) << (unit ? "compiled" : "from source") << file;
    cache->known.insert(path, unit);
    return unit;
}

} // namespace

class RimeQmlCachePlugin : public QGenericPlugin
{
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QGenericPluginFactoryInterface_iid FILE "plugin.json")

public:
    QObject *create(const QString &name, const QString &) override
    {
        if (cache || name.compare(QLatin1StringView("rimeqmlcache"), Qt::CaseInsensitive)) return nullptr;
        const QByteArray shell = qgetenv("RIME_SHELL_DIR");
        cache = new Cache;
        cache->units = RIME_QML_UNITS;
        cache->source = real(RIME_QML_SOURCE);
        cache->shell = shell.isEmpty() ? QByteArray(RIME_SHELL_DEFAULT_DIR) : shell;
        QQmlPrivate::RegisterQmlUnitCacheHook hook { 0, find };
        QQmlPrivate::qmlregister(QQmlPrivate::QmlUnitCacheHookRegistration, &hook);
        return new QObject;
    }
};

#include "plugin.moc"
