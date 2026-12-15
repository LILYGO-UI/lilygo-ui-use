#include "device_service.hpp"

#include <json-c/json.h>
#include <openssl/ec.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/rand.h>
#include <openssl/sha.h>
#include <openssl/ssl.h>
#include <openssl/x509.h>
#include <zlib.h>

#include <arpa/inet.h>
#include <cerrno>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cctype>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <limits.h>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;
namespace fs = std::filesystem;

constexpr char kLauncher[] = "cc.lilygo.ui.Launcher";
constexpr char kStatePath[] = "/run/lilygo-ui-launcher/control-state";
constexpr char kPicturesSocket[] = "/run/lilygo-ui-launcher/pictures.sock";
constexpr char kPicturesPrefix[] = "/Pictures/";
constexpr uint64_t kMaxPictureBytes = 64ULL * 1024 * 1024;
constexpr char kManagementSocket[] = "/run/lilygo-use-management.sock";
constexpr int kPort = 41784;
constexpr size_t kRequestLimit = 16 * 1024;
constexpr size_t kManagementLimit = 4096;
constexpr size_t kResponseLimit = 10 * 1024 * 1024;
constexpr size_t kMaxPixels = 2'000'000;
constexpr size_t kTransferChunkSize = 8 * 1024;
constexpr int kSessionLifetimeSeconds = 120;
constexpr int kMaxConnections = 12;

constexpr int kSocketCloexec =
#if defined(__linux__)
    SOCK_CLOEXEC;
#else
    0;
#endif

struct PeerCredentials {
    pid_t pid = -1;
    uid_t uid = static_cast<uid_t>(-1);
};

bool peer_credentials(int fd, PeerCredentials &result)
{
#if defined(__linux__)
    ucred credentials{};
    socklen_t length = sizeof credentials;
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &credentials, &length) != 0) return false;
    result.pid = credentials.pid;
    result.uid = credentials.uid;
    return true;
#else
    gid_t gid = 0;
    uid_t uid = 0;
    if (getpeereid(fd, &uid, &gid) != 0) return false;
    result.uid = uid;
    return true;
#endif
}

int accept_cloexec(int listener, sockaddr *address, socklen_t *length)
{
#if defined(__linux__)
    return accept4(listener, address, length, SOCK_CLOEXEC);
#else
    const int fd = accept(listener, address, length);
    if (fd >= 0) fcntl(fd, F_SETFD, fcntl(fd, F_GETFD, 0) | FD_CLOEXEC);
    return fd;
#endif
}

class ControlError : public std::runtime_error {
public:
    explicit ControlError(std::string code) : std::runtime_error(code), code_(std::move(code)) {}
    const std::string &code() const { return code_; }

private:
    std::string code_;
};

struct JsonDeleter {
    void operator()(json_object *value) const
    {
        if (value) json_object_put(value);
    }
};
using Json = std::unique_ptr<json_object, JsonDeleter>;

Json parse_json(const std::string &text)
{
    json_tokener *tokener = json_tokener_new();
    if (!tokener) throw std::runtime_error("json_parser_unavailable");
    json_tokener_set_flags(tokener, JSON_TOKENER_STRICT | JSON_TOKENER_VALIDATE_UTF8);
    json_object *value = json_tokener_parse_ex(tokener, text.data(), static_cast<int>(text.size()));
    const auto error = json_tokener_get_error(tokener);
    json_tokener_free(tokener);
    if (error != json_tokener_success || !value) {
        if (value) json_object_put(value);
        throw ControlError("invalid_request");
    }
    return Json(value);
}

std::string json_text(json_object *value)
{
    return value ? json_object_to_json_string_ext(value, JSON_C_TO_STRING_PLAIN) : "null";
}

Json object()
{
    return Json(json_object_new_object());
}

Json array()
{
    return Json(json_object_new_array());
}

void add(json_object *parent, const char *key, json_object *value)
{
    json_object_object_add(parent, key, value);
}

void add_string(json_object *parent, const char *key, const std::string &value)
{
    add(parent, key, json_object_new_string_len(value.data(), static_cast<int>(value.size())));
}

void add_bool(json_object *parent, const char *key, bool value)
{
    add(parent, key, json_object_new_boolean(value));
}

void add_int(json_object *parent, const char *key, int64_t value)
{
    add(parent, key, json_object_new_int64(value));
}

bool field(json_object *value, const char *key, json_object **out)
{
    return value && json_object_is_type(value, json_type_object) && json_object_object_get_ex(value, key, out);
}

std::string string_field(json_object *value, const char *key)
{
    json_object *item = nullptr;
    if (!field(value, key, &item) || !json_object_is_type(item, json_type_string)) {
        throw ControlError("invalid_request");
    }
    const std::string text(json_object_get_string(item), json_object_get_string_len(item));
    if (text.find('\0') != std::string::npos) throw ControlError("invalid_request");
    return text;
}

std::optional<std::string> optional_string_field(json_object *value, const char *key)
{
    json_object *item = nullptr;
    if (!field(value, key, &item)) return std::nullopt;
    if (!json_object_is_type(item, json_type_string)) throw ControlError("invalid_request");
    return std::string(json_object_get_string(item));
}

int64_t integer_field(json_object *value, const char *key)
{
    json_object *item = nullptr;
    if (!field(value, key, &item) || !json_object_is_type(item, json_type_int)) {
        throw ControlError("invalid_request");
    }
    return json_object_get_int64(item);
}

bool boolean_field(json_object *value, const char *key)
{
    json_object *item = nullptr;
    if (!field(value, key, &item) || !json_object_is_type(item, json_type_boolean)) {
        throw ControlError("invalid_request");
    }
    return json_object_get_boolean(item) != 0;
}

bool has_field(json_object *value, const char *key)
{
    json_object *unused = nullptr;
    return field(value, key, &unused);
}

bool exact_keys(json_object *value, std::initializer_list<const char *> expected)
{
    if (!value || !json_object_is_type(value, json_type_object)) return false;
    std::set<std::string> wanted;
    for (const char *key : expected) wanted.emplace(key);
    std::set<std::string> actual;
    json_object_object_foreach(value, key, unused)
    {
        actual.emplace(key);
    }
    return actual == wanted;
}

std::string read_file(const fs::path &path, size_t limit = 1024 * 1024)
{
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("file_unavailable");
    std::string data;
    data.resize(limit + 1);
    input.read(data.data(), static_cast<std::streamsize>(data.size()));
    const auto count = input.gcount();
    if (count < 0 || static_cast<size_t>(count) > limit) throw std::runtime_error("file_too_large");
    data.resize(static_cast<size_t>(count));
    return data;
}

void ensure_directory(const fs::path &path, mode_t mode)
{
    std::error_code error;
    fs::create_directories(path, error);
    if (error) throw std::runtime_error("state_directory_unavailable");
    struct stat info {};
    if (stat(path.c_str(), &info) != 0 || !S_ISDIR(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & 0077)) {
        throw std::runtime_error("unsafe_state_directory");
    }
    chmod(path.c_str(), mode);
}

void write_all_fd(int fd, const void *data, size_t size)
{
    const auto *bytes = static_cast<const unsigned char *>(data);
    while (size) {
        const ssize_t count = write(fd, bytes, size);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) throw std::runtime_error("write_failed");
        bytes += count;
        size -= static_cast<size_t>(count);
    }
}

void atomic_write(const fs::path &path, const std::string &data, mode_t mode)
{
    const auto directory = path.parent_path();
    const std::string temporary = "." + path.filename().string() + "-" + std::to_string(getpid()) + "-" +
                                  std::to_string(static_cast<unsigned long long>(Clock::now().time_since_epoch().count()));
    const auto temporary_path = directory / temporary;
    const int fd = open(temporary_path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, mode);
    if (fd < 0) throw std::runtime_error("state_write_failed");
    try {
        write_all_fd(fd, data.data(), data.size());
        if (fsync(fd) != 0) throw std::runtime_error("state_write_failed");
        close(fd);
        if (rename(temporary_path.c_str(), path.c_str()) != 0) throw std::runtime_error("state_write_failed");
    } catch (...) {
        close(fd);
        unlink(temporary_path.c_str());
        throw;
    }
}

std::vector<unsigned char> random_bytes(size_t size)
{
    std::vector<unsigned char> result(size);
    if (size && RAND_bytes(result.data(), static_cast<int>(size)) != 1) throw std::runtime_error("random_failed");
    return result;
}

bool decimal_device_id(const std::string &value)
{
    return value.size() == 4 && std::all_of(value.begin(), value.end(), [](unsigned char c) {
        return c >= '0' && c <= '9';
    });
}

uint32_t random_u32()
{
    const auto bytes = random_bytes(sizeof(uint32_t));
    return (static_cast<uint32_t>(bytes[0]) << 24) | (static_cast<uint32_t>(bytes[1]) << 16) |
           (static_cast<uint32_t>(bytes[2]) << 8) | static_cast<uint32_t>(bytes[3]);
}

std::string random_device_id()
{
    constexpr uint32_t kRange = 10'000;
    constexpr uint32_t kLimit = std::numeric_limits<uint32_t>::max() -
                                 (std::numeric_limits<uint32_t>::max() % kRange);
    uint32_t value = 0;
    do {
        value = random_u32();
    } while (value >= kLimit);
    std::ostringstream output;
    output << std::setw(4) << std::setfill('0') << (value % kRange);
    return output.str();
}

std::string hex(const unsigned char *data, size_t size)
{
    static constexpr char digits[] = "0123456789abcdef";
    std::string result;
    result.reserve(size * 2);
    for (size_t i = 0; i < size; ++i) {
        result.push_back(digits[data[i] >> 4]);
        result.push_back(digits[data[i] & 15]);
    }
    return result;
}

std::string sha256(const unsigned char *data, size_t size)
{
    unsigned char digest[SHA256_DIGEST_LENGTH];
    SHA256(data, size, digest);
    return hex(digest, sizeof digest);
}

std::string sha256(const std::string &value)
{
    return sha256(reinterpret_cast<const unsigned char *>(value.data()), value.size());
}

std::string load_device_id(const fs::path &state_dir)
{
    const fs::path path = state_dir / "device-id";
    if (fs::exists(path)) {
        std::string value = read_file(path, 16);
        if (!value.empty() && value.back() == '\n') value.pop_back();
        if (!decimal_device_id(value)) throw std::runtime_error("device_id_unavailable");
        return value;
    }
    const std::string value = random_device_id();
    atomic_write(path, value + "\n", 0600);
    return value;
}

bool hex_string(const std::string &value, size_t length)
{
    if (value.size() != length) return false;
    return std::all_of(value.begin(), value.end(), [](unsigned char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
    });
}

std::vector<unsigned char> decode_hex(const std::string &value)
{
    if (value.size() % 2) throw ControlError("invalid_pairing");
    std::vector<unsigned char> result(value.size() / 2);
    for (size_t i = 0; i < result.size(); ++i) {
        unsigned int byte = 0;
        if (sscanf(value.substr(i * 2, 2).c_str(), "%2x", &byte) != 1) throw ControlError("invalid_pairing");
        result[i] = static_cast<unsigned char>(byte);
    }
    return result;
}

std::string base64(const unsigned char *data, size_t size, bool url = false, bool padding = true)
{
    static constexpr char normal[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    static constexpr char safe[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    const char *alphabet = url ? safe : normal;
    std::string result;
    result.reserve((size + 2) / 3 * 4);
    for (size_t i = 0; i < size; i += 3) {
        const size_t remaining = std::min<size_t>(3, size - i);
        const unsigned value = (static_cast<unsigned>(data[i]) << 16) |
                               (remaining > 1 ? static_cast<unsigned>(data[i + 1]) << 8 : 0) |
                               (remaining > 2 ? static_cast<unsigned>(data[i + 2]) : 0);
        result.push_back(alphabet[(value >> 18) & 63]);
        result.push_back(alphabet[(value >> 12) & 63]);
        result.push_back(remaining > 1 ? alphabet[(value >> 6) & 63] : '=');
        result.push_back(remaining > 2 ? alphabet[value & 63] : '=');
    }
    if (!padding) while (!result.empty() && result.back() == '=') result.pop_back();
    return result;
}

int base64_digit(unsigned char value)
{
    if (value >= 'A' && value <= 'Z') return value - 'A';
    if (value >= 'a' && value <= 'z') return value - 'a' + 26;
    if (value >= '0' && value <= '9') return value - '0' + 52;
    if (value == '+') return 62;
    if (value == '/') return 63;
    return -1;
}

std::vector<unsigned char> decode_base64(const std::string &value)
{
    if (value.empty() || value.size() % 4 != 0 || value.size() > 4 * ((kTransferChunkSize + 2) / 3)) {
        throw ControlError("invalid_file_chunk");
    }
    size_t padding = 0;
    if (!value.empty() && value.back() == '=') ++padding;
    if (value.size() > 1 && value[value.size() - 2] == '=') ++padding;
    if (padding > 2 || (padding && value.find('=', 0) != value.size() - padding)) {
        throw ControlError("invalid_file_chunk");
    }
    std::vector<unsigned char> result;
    result.reserve(value.size() / 4 * 3 - padding);
    for (size_t i = 0; i < value.size(); i += 4) {
        const int a = base64_digit(static_cast<unsigned char>(value[i]));
        const int b = base64_digit(static_cast<unsigned char>(value[i + 1]));
        const int c = value[i + 2] == '=' ? 0 : base64_digit(static_cast<unsigned char>(value[i + 2]));
        const int d = value[i + 3] == '=' ? 0 : base64_digit(static_cast<unsigned char>(value[i + 3]));
        if (a < 0 || b < 0 || c < 0 || d < 0 ||
            (value[i + 2] == '=' && value[i + 3] != '=') ||
            (i + 4 != value.size() && (value[i + 2] == '=' || value[i + 3] == '=')) ||
            (value[i + 2] == '=' && (b & 15) != 0) ||
            (value[i + 3] == '=' && (c & 3) != 0)) {
            throw ControlError("invalid_file_chunk");
        }
        const unsigned combined = (static_cast<unsigned>(a) << 18) | (static_cast<unsigned>(b) << 12) |
                                   (static_cast<unsigned>(c) << 6) | static_cast<unsigned>(d);
        result.push_back(static_cast<unsigned char>((combined >> 16) & 255));
        if (value[i + 2] != '=') result.push_back(static_cast<unsigned char>((combined >> 8) & 255));
        if (value[i + 3] != '=') result.push_back(static_cast<unsigned char>(combined & 255));
    }
    if (result.empty() || result.size() > kTransferChunkSize) throw ControlError("invalid_file_chunk");
    return result;
}

std::string lower_ascii(std::string value)
{
    std::transform(value.begin(), value.end(), value.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return value;
}

std::string sha256_fd(int fd)
{
    EVP_MD_CTX *context = EVP_MD_CTX_new();
    if (!context || EVP_DigestInit_ex(context, EVP_sha256(), nullptr) != 1) {
        if (context) EVP_MD_CTX_free(context);
        throw ControlError("file_checksum_failed");
    }
    std::array<unsigned char, 64 * 1024> buffer{};
    try {
        for (;;) {
            const ssize_t count = read(fd, buffer.data(), buffer.size());
            if (count < 0 && errno == EINTR) continue;
            if (count < 0) throw ControlError("file_read_failed");
            if (count == 0) break;
            if (EVP_DigestUpdate(context, buffer.data(), static_cast<size_t>(count)) != 1) {
                throw ControlError("file_checksum_failed");
            }
        }
        unsigned char digest[EVP_MAX_MD_SIZE]{};
        unsigned int length = 0;
        if (EVP_DigestFinal_ex(context, digest, &length) != 1 || length != SHA256_DIGEST_LENGTH) {
            throw ControlError("file_checksum_failed");
        }
        EVP_MD_CTX_free(context);
        return hex(digest, length);
    } catch (...) {
        EVP_MD_CTX_free(context);
        throw;
    }
}

std::string sha256_file(const fs::path &path)
{
    const int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) throw ControlError(errno == ENOENT ? "file_not_found" : "file_open_failed");
    try {
        const std::string result = sha256_fd(fd);
        close(fd);
        return result;
    } catch (...) {
        close(fd);
        throw;
    }
}

bool path_is_within(const fs::path &root, const fs::path &path)
{
    const fs::path relative = path.lexically_relative(root);
    if (relative.empty() || relative == "..") return false;
    if (relative == ".") return true;
    const auto first = relative.begin();
    return first == relative.end() || *first != "..";
}

fs::path safe_transfer_path(const std::string &raw)
{
    // This virtual prefix is never a filesystem root or a download source.
    if (raw.rfind(kPicturesPrefix, 0) == 0) throw ControlError("file_path_not_allowed");
    if (raw.empty() || raw.size() >= PATH_MAX || raw.front() != '/' || raw.find('\0') != std::string::npos) {
        throw ControlError("invalid_file_path");
    }
    const fs::path requested(raw);
    for (const auto &part : requested) {
        if (part == ".." || part == ".") throw ControlError("invalid_file_path");
    }
    const fs::path parent = requested.parent_path();
    std::error_code error;
    const fs::path canonical_parent = fs::canonical(parent, error);
    if (error || !fs::is_directory(canonical_parent)) throw ControlError("file_directory_unavailable");
    const char *root_override = std::getenv("LILYGO_USE_FILE_ROOT");
    std::vector<fs::path> roots;
    if (root_override && *root_override) {
        if (*root_override != '/') throw ControlError("invalid_file_root");
        roots.emplace_back(root_override);
    } else {
        const char *state_override = std::getenv("LILYGO_USE_STATE_DIR");
        roots.emplace_back(state_override && *state_override ? fs::path(state_override) / "files"
                                                               : fs::path("/var/lib/lilygo-use/files"));
        roots.emplace_back("/tmp");
        roots.emplace_back("/var/tmp");
    }
    bool permitted = false;
    for (const auto &root : roots) {
        const fs::path canonical_root = fs::canonical(root, error);
        if (!error && path_is_within(canonical_root, canonical_parent)) {
            permitted = true;
            break;
        }
    }
    if (!permitted) throw ControlError("file_path_not_allowed");
    const fs::path target = canonical_parent / requested.filename();
    const fs::file_status status = fs::symlink_status(target, error);
    if (error && error != std::errc::no_such_file_or_directory) throw ControlError("file_path_unavailable");
    if (!error && fs::is_symlink(status)) throw ControlError("file_symlink_not_allowed");
    return target;
}

void close_fd(int &fd)
{
    if (fd >= 0) {
        close(fd);
        fd = -1;
    }
}

std::string random_token()
{
    const auto bytes = random_bytes(32);
    return base64(bytes.data(), bytes.size(), true, false);
}

std::string token_id()
{
    const auto bytes = random_bytes(16);
    return hex(bytes.data(), bytes.size());
}

std::string pairing_code(const std::string &fingerprint, const std::string &client_nonce,
                         const std::string &server_nonce)
{
    if (!hex_string(fingerprint, 64) || !hex_string(client_nonce, 64) || !hex_string(server_nonce, 64)) {
        throw ControlError("invalid_pairing");
    }
    constexpr char prefix[] = "lilygo-use-pair-v1";
    const auto a = decode_hex(fingerprint);
    const auto b = decode_hex(client_nonce);
    const auto c = decode_hex(server_nonce);
    // The v1 protocol hashes the terminating NUL before the fingerprint.
    std::vector<unsigned char> input(prefix, prefix + sizeof(prefix));
    input.insert(input.end(), a.begin(), a.end());
    input.insert(input.end(), b.begin(), b.end());
    input.insert(input.end(), c.begin(), c.end());
    unsigned char digest[SHA256_DIGEST_LENGTH];
    SHA256(input.data(), input.size(), digest);
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i) value = (value << 8) | digest[i];
    std::ostringstream out;
    out << std::setw(8) << std::setfill('0') << (value % 100000000ULL);
    return out.str();
}

bool constant_time_equal(const std::string &a, const std::string &b)
{
    if (a.size() != b.size()) return false;
    return CRYPTO_memcmp(a.data(), b.data(), a.size()) == 0;
}

std::vector<std::string> split_words(const std::string &value)
{
    std::istringstream input(value);
    std::vector<std::string> result;
    for (std::string item; input >> item;) result.push_back(std::move(item));
    return result;
}

std::vector<std::string> split_nul(const std::string &value)
{
    std::vector<std::string> result;
    size_t start = 0;
    while (start < value.size()) {
        const size_t end = value.find('\0', start);
        const size_t length = end == std::string::npos ? value.size() - start : end - start;
        if (length) result.emplace_back(value.data() + start, length);
        if (end == std::string::npos) break;
        start = end + 1;
    }
    return result;
}

fs::path control_state_path()
{
    const char *override = std::getenv("LILYGO_USE_CONTROL_STATE");
    return override && *override ? fs::path(override) : fs::path(kStatePath);
}

std::string proc_file(pid_t pid, const char *name, size_t limit = 8192)
{
    return read_file(fs::path("/proc") / std::to_string(pid) / name, limit);
}

std::string proc_cmdline(pid_t pid)
{
    return proc_file(pid, "cmdline", 16 * 1024);
}

std::string real_path(const fs::path &path)
{
    std::array<char, PATH_MAX> buffer{};
    if (!realpath(path.c_str(), buffer.data())) throw ControlError("unverified_foreground");
    return buffer.data();
}

struct Foreground {
    int64_t epoch = 0;
    pid_t parent = 0;
    pid_t pid = 0;
    uid_t uid = 0;
    std::string app;
    std::string orientation;
    std::string generation;
};

int64_t status_number(pid_t pid, const char *name, int index)
{
    std::istringstream input(proc_file(pid, "status", 16 * 1024));
    std::string line;
    while (std::getline(input, line)) {
        const std::string prefix = std::string(name) + ":";
        if (line.rfind(prefix, 0) != 0) continue;
        std::istringstream values(line.substr(prefix.size()));
        int64_t value = 0;
        for (int i = 0; i <= index; ++i) {
            if (!(values >> value)) throw ControlError("unverified_foreground");
        }
        return value;
    }
    throw ControlError("unverified_foreground");
}

std::string start_time(pid_t pid)
{
    const std::string stat = proc_file(pid, "stat", 4096);
    const size_t close = stat.rfind(')');
    if (close == std::string::npos) throw ControlError("unverified_foreground");
    std::istringstream values(stat.substr(close + 1));
    std::vector<std::string> fields;
    for (std::string value; values >> value;) fields.push_back(std::move(value));
    if (fields.size() <= 19) throw ControlError("unverified_foreground");
    return fields[19];
}

bool valid_app_id(const std::string &app)
{
    if (app.size() < 14 || app.size() > 73 || app.rfind("cc.lilygo.ui.", 0) != 0) return false;
    const std::string suffix = app.substr(13);
    if (suffix.empty() || !std::isalnum(static_cast<unsigned char>(suffix[0]))) return false;
    return std::all_of(suffix.begin(), suffix.end(), [](unsigned char c) {
        return std::isalnum(c) || c == '_' || c == '-';
    });
}

// parse_json already validates UTF-8. C1 controls are encoded as C2 80..9F,
// not arbitrary continuation bytes such as those in Chinese text.
bool valid_input(const std::string &text)
{
    if (text.empty() || text.size() > 1024) return false;
    unsigned char last = 0;
    for (unsigned char byte : text) {
        if (byte < 32 || byte == 127 || (last == 0xc2 && byte >= 0x80 && byte < 0xa0)) return false;
        last = byte;
    }
    return true;
}

bool picture_name(const std::string &raw)
{
    if (raw.rfind(kPicturesPrefix, 0) != 0) return false;
    const auto name = raw.substr(sizeof(kPicturesPrefix) - 1);
    if (!valid_input(name) || name.size() > 255 || name.front() == '.' || name.find_first_of("/\\") != std::string::npos)
        throw ControlError("invalid_file_path");
    const auto ext = lower_ascii(fs::path(name).extension());
    if (ext != ".png" && ext != ".jpg" && ext != ".jpeg" && ext != ".ppm") throw ControlError("invalid_picture");
    return true;
}

bool pictures_available()
{
    const auto *root = std::getenv("LILYGO_USE_FILE_ROOT");
    struct stat socket_info{};
    return !(root && *root) && lstat(kPicturesSocket, &socket_info) == 0 && S_ISSOCK(socket_info.st_mode) &&
           socket_info.st_uid == 0 && !(socket_info.st_mode & 0007);
}

// Launcher manifests describe installation, not permission. Never derive an
// executable or an OPEN command from an unchecked remote string.
class AppPolicy {
public:
    explicit AppPolicy(const fs::path &config, fs::path manifests = "/usr/share/launcher/apps",
                       fs::path binaries = "/usr/bin") : manifests_(std::move(manifests)), binaries_(std::move(binaries))
    {
        const Json policy = parse_json(read_file(config, 128 * 1024));
        json_object *blocked = nullptr;
        if (!exact_keys(policy.get(), {"blocked_apps"}) || !field(policy.get(), "blocked_apps", &blocked) ||
            !json_object_is_type(blocked, json_type_array))
            throw std::runtime_error("invalid_local_app_policy: expected {\"blocked_apps\":[...]}; migrate control.json");
        for (size_t i = 0; i < json_object_array_length(blocked); ++i) {
            auto *item = json_object_array_get_idx(blocked, i);
            if (!json_object_is_type(item, json_type_string)) throw std::runtime_error("invalid_local_app_policy");
            const std::string id(json_object_get_string(item), json_object_get_string_len(item));
            if (!valid_app_id(id)) throw std::runtime_error("invalid_local_app_policy");
            blocked_.insert(id);
        }
    }

    bool allowed(const std::string &id) const { return valid_app_id(id) && !blocked_.count(id); }

    bool installed(const std::string &id, std::string *name = nullptr) const
    {
        if (!allowed(id) || id == kLauncher) return false;
        const auto path = manifests_ / (id + ".json");
        try {
            if (!fs::is_regular_file(fs::symlink_status(path))) return false;
            auto entry = parse_json(read_file(path, 65536));
            if (integer_field(entry.get(), "schema_version") != 2 || string_field(entry.get(), "id") != id) return false;
            auto label = string_field(entry.get(), "name");
            auto binary = fs::canonical(manifests_ / string_field(entry.get(), "executable"));
            if (label.empty() || label.size() >= 96 || binary.parent_path() != binaries_ ||
                !fs::is_regular_file(binary) || access(binary.c_str(), X_OK) != 0) return false;
            if (name) *name = label;
            return true;
        } catch (const std::runtime_error &) {
            return false;  // A broken or concurrently removed manifest cannot hide other apps.
        }
    }

    void describe(json_object *result) const
    {
        std::map<std::string, std::string> entries;
        if (allowed(kLauncher)) entries[kLauncher] = "Launcher";
        std::error_code ec;
        for (fs::directory_iterator it(manifests_, ec), end; !ec && it != end; it.increment(ec)) {
            if (it->path().extension() != ".json") continue;
            const auto id = it->path().stem().string();
            std::string name;
            if (installed(id, &name)) entries.emplace(id, name);
        }
        Json ids = array(), catalog = array();
        for (const auto &[id, name] : entries) {
            json_object_array_add(ids.get(), json_object_new_string(id.c_str()));
            Json app = object();
            add_string(app.get(), "id", id);
            add_string(app.get(), "name", name);
            add_bool(app.get(), "launchable", id != kLauncher);
            json_object_array_add(catalog.get(), app.release());
        }
        add_string(result, "app_policy", "denylist");
        add(result, "apps", ids.release());  // Preserve the public list of string IDs.
        add(result, "app_catalog", catalog.release());
        if (ec) add_string(result, "catalog_error", "manifest_directory_unavailable");
    }

private:
    fs::path manifests_, binaries_;
    std::set<std::string> blocked_;
};

bool trusted_child_image(const fs::path &record, const std::vector<std::string> &state,
                         const std::string &started, const struct stat &binary, uid_t owner)
{
    struct stat info{};
    if (lstat(record.c_str(), &info) || !S_ISREG(info.st_mode) || info.st_uid != owner || (info.st_mode & 0022)) return false;
    auto identity = state;
    identity.insert(identity.end(), {started, std::to_string(binary.st_dev), std::to_string(binary.st_ino)});
    try { return split_words(read_file(record, 512)) == identity; }
    catch (const std::runtime_error &) { return false; }
}

Foreground read_foreground()
{
    struct stat info {};
    const fs::path state_path = control_state_path();
    const uid_t expected_owner = std::getenv("LILYGO_USE_CONTROL_STATE") ? geteuid() : 0;
    if (lstat(state_path.c_str(), &info) != 0 || !S_ISREG(info.st_mode) || info.st_uid != expected_owner ||
        (info.st_mode & 0022)) {
        throw ControlError("unverified_launcher");
    }
    const auto words = split_words(read_file(state_path, 256));
    if (words.size() != 5) throw ControlError("unverified_launcher");
    Foreground state;
    try {
        state.epoch = std::stoll(words[0]);
        state.parent = static_cast<pid_t>(std::stol(words[1]));
        state.pid = static_cast<pid_t>(std::stol(words[2]));
    } catch (...) {
        throw ControlError("unverified_launcher");
    }
    state.app = words[3];
    state.orientation = words[4];
    if (state.epoch <= 0 || state.parent <= 1 ||
        (state.orientation != "portrait" && state.orientation != "landscape")) {
        throw ControlError("unverified_launcher");
    }
    if (state.app == "transition") throw ControlError("foreground_transition");
    if (state.app == "private") throw ControlError("sensitive_screen");
    if (state.pid <= 1 || !valid_app_id(state.app)) throw ControlError("unverified_foreground");

    const auto parent_args = split_nul(proc_cmdline(state.parent));
    if (parent_args.empty() || parent_args[0] != "/usr/bin/lilygo-ui-launcher") {
        throw ControlError("unverified_launcher");
    }
    const auto started = start_time(state.pid);
    if (state.app == kLauncher) {
        if (state.pid != state.parent) throw ControlError("unverified_launcher");
    } else {
        const auto args = split_nul(proc_cmdline(state.pid));
        if (args.size() < 3 || args[1] != "--app-id" || args[2] != state.app) {
            throw ControlError("unverified_foreground");
        }
        state.uid = static_cast<uid_t>(status_number(state.pid, "Uid", 1));
        if (status_number(state.pid, "PPid", 0) != state.parent || state.uid == 0) {
            throw ControlError("unverified_foreground");
        }
        const auto manifest = fs::path("/usr/share/launcher/apps") / (state.app + ".json");
        struct stat manifest_info{};
        if (lstat(manifest.c_str(), &manifest_info) || !S_ISREG(manifest_info.st_mode))
            throw ControlError("unverified_foreground");
        const Json entry = parse_json(read_file(manifest, 64 * 1024));
        const std::string id = string_field(entry.get(), "id");
        const std::string executable = string_field(entry.get(), "executable");
        const std::string expected = real_path(manifest.parent_path() / executable);
        struct stat binary{}, actual{};
        if (integer_field(entry.get(), "schema_version") != 2 || id != state.app ||
            fs::path(expected).parent_path() != "/usr/bin" || real_path(args[0]) != expected ||
            stat(expected.c_str(), &binary) || !S_ISREG(binary.st_mode)) {
            throw ControlError("unverified_foreground");
        }
        const auto exe = fs::path("/proc") / std::to_string(state.pid) / "exe";
        if (stat(exe.c_str(), &actual) == 0) {
            if (actual.st_dev != binary.st_dev || actual.st_ino != binary.st_ino) throw ControlError("unverified_foreground");
        } else {
            if (errno != EACCES && errno != EPERM) throw ControlError("unverified_foreground");
            const auto record = state_path.parent_path() / "control-image";
            struct stat info{};
            if (lstat(record.c_str(), &info) && errno == ENOENT)
                throw ControlError("foreground_attestation_unavailable");
            if (!trusted_child_image(record, words, started, binary, expected_owner))
                throw ControlError("unverified_foreground");
        }
    }
    state.generation = std::to_string(state.parent) + "." + std::to_string(state.epoch) + "." +
                       std::to_string(state.pid) + "." + started;
    return state;
}

class Io {
public:
    explicit Io(int fd, SSL *ssl = nullptr) : fd_(fd), ssl_(ssl) {}
    Io(const Io &) = delete;
    Io &operator=(const Io &) = delete;
    ~Io()
    {
        close();
    }

    int fd() const { return fd_; }

    void close()
    {
        if (ssl_) {
            SSL_shutdown(ssl_);
            SSL_free(ssl_);
            ssl_ = nullptr;
        }
        if (fd_ >= 0) {
            ::close(fd_);
            fd_ = -1;
        }
    }

    void shutdown()
    {
        if (fd_ >= 0) ::shutdown(fd_, SHUT_RDWR);
    }

    ssize_t read_some(void *data, size_t size)
    {
        for (;;) {
            const int result = ssl_ ? SSL_read(ssl_, data, static_cast<int>(size))
                                    : static_cast<int>(::recv(fd_, data, size, 0));
            if (result < 0 && errno == EINTR) continue;
            return result;
        }
    }

    void write_all(const void *data, size_t size)
    {
        const auto *bytes = static_cast<const unsigned char *>(data);
        while (size) {
            const int result = ssl_ ? SSL_write(ssl_, bytes, static_cast<int>(size))
                                    : static_cast<int>(::send(fd_, bytes, size, MSG_NOSIGNAL));
            if (result < 0 && errno == EINTR) continue;
            if (result <= 0) throw std::runtime_error("connection_closed");
            bytes += result;
            size -= static_cast<size_t>(result);
        }
    }

    std::string line(size_t limit)
    {
        std::string result;
        result.reserve(std::min<size_t>(limit, 256));
        char byte = 0;
        while (result.size() <= limit) {
            const ssize_t count = read_some(&byte, 1);
            if (count == 0) throw std::runtime_error("connection_closed");
            if (count < 0) throw std::runtime_error("connection_read_failed");
            result.push_back(byte);
            if (byte == '\n') return result;
        }
        throw ControlError("invalid_request");
    }

    std::vector<unsigned char> exact(size_t size)
    {
        std::vector<unsigned char> result(size);
        size_t offset = 0;
        while (offset < size) {
            const ssize_t count = read_some(result.data() + offset, size - offset);
            if (count <= 0) throw std::runtime_error("connection_closed");
            offset += static_cast<size_t>(count);
        }
        return result;
    }

private:
    int fd_ = -1;
    SSL *ssl_ = nullptr;
};

void set_timeout(int fd, int seconds)
{
    timeval value{seconds, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &value, sizeof value);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &value, sizeof value);
}

// The broker retains ProtectHome and never receives a user home or directory
// descriptor. The Launcher imports just this verified, read-only file.
void import_picture(const Foreground &desktop, const fs::path &source, const std::string &name,
                    uint64_t size, const std::string &digest, bool overwrite)
{
#if defined(__linux__)
    Io file(open(source.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC));
    if (file.fd() < 0) throw ControlError("file_open_failed");
    Io channel(socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0));
    if (channel.fd() < 0) throw ControlError("pictures_unavailable");
    set_timeout(channel.fd(), 22);
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    std::strcpy(address.sun_path, kPicturesSocket);
    if (connect(channel.fd(), reinterpret_cast<sockaddr *>(&address), sizeof(address)))
        throw ControlError("pictures_unavailable");
    PeerCredentials peer;
    if (!peer_credentials(channel.fd(), peer) || peer.uid != 0 || peer.pid != desktop.parent)
        throw ControlError("unverified_launcher");
    std::string packet = "P1 " + std::to_string(desktop.epoch) + (overwrite ? " 1 " : " 0 ") +
                         std::to_string(size) + " " + digest + "\n" + name;
    iovec vector{packet.data(), packet.size()};
    alignas(cmsghdr) char ancillary[CMSG_SPACE(sizeof(int))]{};
    msghdr message{};
    message.msg_iov = &vector;
    message.msg_iovlen = 1;
    message.msg_control = ancillary;
    message.msg_controllen = sizeof(ancillary);
    auto *c = CMSG_FIRSTHDR(&message);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof(int));
    const int fd = file.fd();
    std::memcpy(CMSG_DATA(c), &fd, sizeof(fd));
    if (sendmsg(channel.fd(), &message, MSG_NOSIGNAL) != ssize_t(packet.size())) throw ControlError("pictures_unavailable");
    char reply[64];
    const auto n = channel.read_some(reply, sizeof(reply));
    if (n <= 0) throw ControlError("unknown");
    const std::string status(reply, size_t(n));
    if (status != "ok") throw ControlError(status);
#else
    (void)desktop; (void)source; (void)name; (void)size; (void)digest; (void)overwrite;
    throw ControlError("pictures_unavailable");
#endif
}

int connect_abstract(const std::string &name)
{
    int fd = socket(AF_UNIX, SOCK_STREAM | kSocketCloexec, 0);
    if (fd < 0) throw ControlError("endpoint_unavailable");
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    if (name.size() + 1 >= sizeof address.sun_path) {
        close(fd);
        throw ControlError("endpoint_unavailable");
    }
    memcpy(address.sun_path + 1, name.data(), name.size());
    const socklen_t length = static_cast<socklen_t>(offsetof(sockaddr_un, sun_path) + 1 + name.size());
    if (connect(fd, reinterpret_cast<sockaddr *>(&address), length) != 0) {
        const bool refused = errno == ECONNREFUSED;
        close(fd);
        throw ControlError(refused ? "endpoint_not_installed" : "endpoint_unavailable");
    }
    return fd;
}

struct NativeReply {
    Json meta;
    std::vector<unsigned char> pixels;
};

NativeReply native_call(const Foreground &state, const std::string &command, bool action)
{
    const int fd = connect_abstract("lilygo-ui.control.v1." + std::to_string(state.pid));
    Io io(fd);
    set_timeout(fd, 5);
    PeerCredentials credentials;
    if (!peer_credentials(fd, credentials) ||
        (credentials.pid >= 0 && credentials.pid != state.pid) ||
        credentials.uid != state.uid) {
        throw ControlError("unverified_foreground");
    }
    const std::string request = command + "\n";
    bool sent = false;
    try {
        io.write_all(request.data(), request.size());
        sent = true;
        const auto header = io.exact(8);
        uint32_t meta_length = 0;
        uint32_t pixel_length = 0;
        memcpy(&meta_length, header.data(), 4);
        memcpy(&pixel_length, header.data() + 4, 4);
        meta_length = ntohl(meta_length);
        pixel_length = ntohl(pixel_length);
        if (meta_length == 0 || meta_length > 512 * 1024 || pixel_length > 3 * kMaxPixels) {
            throw ControlError("protocol_error");
        }
        const auto meta_bytes = io.exact(meta_length);
        Json meta = parse_json(std::string(reinterpret_cast<const char *>(meta_bytes.data()), meta_bytes.size()));
        const std::string status = string_field(meta.get(), "status");
        if (status != "ok" && status != "dispatched") throw ControlError(status);
        auto pixels = io.exact(pixel_length);
        return {std::move(meta), std::move(pixels)};
    } catch (const ControlError &) {
        throw;
    } catch (...) {
        throw ControlError(sent && action ? "unknown" : "endpoint_unavailable");
    }
}

void append_u32(std::vector<unsigned char> &out, uint32_t value)
{
    out.push_back(static_cast<unsigned char>((value >> 24) & 255));
    out.push_back(static_cast<unsigned char>((value >> 16) & 255));
    out.push_back(static_cast<unsigned char>((value >> 8) & 255));
    out.push_back(static_cast<unsigned char>(value & 255));
}

void png_chunk(std::vector<unsigned char> &out, const char type[4], const unsigned char *data, size_t size)
{
    append_u32(out, static_cast<uint32_t>(size));
    const size_t start = out.size();
    out.insert(out.end(), type, type + 4);
    if (size) out.insert(out.end(), data, data + size);
    const uLong checksum = crc32(0, out.data() + start, static_cast<uInt>(4 + size));
    append_u32(out, static_cast<uint32_t>(checksum));
}

std::vector<unsigned char> png_rgb(const std::vector<unsigned char> &rgb, int width, int height, int rotation)
{
    if (width <= 0 || height <= 0 || width > 4096 || height > 4096 ||
        static_cast<size_t>(width) * static_cast<size_t>(height) > kMaxPixels ||
        rgb.size() != static_cast<size_t>(width) * static_cast<size_t>(height) * 3 ||
        (rotation != 0 && rotation != 90 && rotation != 180 && rotation != 270)) {
        throw ControlError("capture_unsupported");
    }
    const bool transpose = rotation == 90 || rotation == 270;
    const int output_width = transpose ? height : width;
    const int output_height = transpose ? width : height;
    std::vector<unsigned char> scanlines(static_cast<size_t>(output_height) * (1 + output_width * 3));
    for (int y = 0; y < output_height; ++y) {
        unsigned char *row = scanlines.data() + static_cast<size_t>(y) * (1 + output_width * 3);
        for (int x = 0; x < output_width; ++x) {
            int source_x = x;
            int source_y = y;
            if (rotation == 90) {
                source_x = width - 1 - y;
                source_y = x;
            } else if (rotation == 180) {
                source_x = width - 1 - x;
                source_y = height - 1 - y;
            } else if (rotation == 270) {
                source_x = y;
                source_y = height - 1 - x;
            }
            const auto *source = rgb.data() + (static_cast<size_t>(source_y) * width + source_x) * 3;
            auto *destination = row + 1 + static_cast<size_t>(x) * 3;
            std::copy(source, source + 3, destination);
        }
    }
    uLongf compressed_size = compressBound(scanlines.size());
    std::vector<unsigned char> compressed(compressed_size);
    if (compress2(compressed.data(), &compressed_size, scanlines.data(), scanlines.size(), Z_BEST_SPEED) != Z_OK) {
        throw ControlError("capture_unsupported");
    }
    compressed.resize(compressed_size);
    std::vector<unsigned char> result;
    result.reserve(64 + compressed.size());
    static constexpr unsigned char signature[] = {137, 80, 78, 71, 13, 10, 26, 10};
    result.insert(result.end(), std::begin(signature), std::end(signature));
    unsigned char header[13]{};
    header[0] = static_cast<unsigned char>((output_width >> 24) & 255);
    header[1] = static_cast<unsigned char>((output_width >> 16) & 255);
    header[2] = static_cast<unsigned char>((output_width >> 8) & 255);
    header[3] = static_cast<unsigned char>(output_width & 255);
    header[4] = static_cast<unsigned char>((output_height >> 24) & 255);
    header[5] = static_cast<unsigned char>((output_height >> 16) & 255);
    header[6] = static_cast<unsigned char>((output_height >> 8) & 255);
    header[7] = static_cast<unsigned char>(output_height & 255);
    header[8] = 8;
    header[9] = 2;
    png_chunk(result, "IHDR", header, sizeof header);
    png_chunk(result, "IDAT", compressed.data(), compressed.size());
    png_chunk(result, "IEND", nullptr, 0);
    return result;
}

struct Certificate {
    SSL_CTX *context = nullptr;
    std::string fingerprint;

    Certificate() = default;
    Certificate(const Certificate &) = delete;
    Certificate &operator=(const Certificate &) = delete;
    Certificate(Certificate &&other) noexcept : context(other.context), fingerprint(std::move(other.fingerprint))
    {
        other.context = nullptr;
    }
    Certificate &operator=(Certificate &&other) noexcept
    {
        if (this == &other) return *this;
        if (context) SSL_CTX_free(context);
        context = other.context;
        fingerprint = std::move(other.fingerprint);
        other.context = nullptr;
        return *this;
    }
    ~Certificate()
    {
        if (context) SSL_CTX_free(context);
    }
};

void write_pem_key(const fs::path &path, EVP_PKEY *key)
{
    const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) throw std::runtime_error("certificate_write_failed");
    FILE *file = fdopen(fd, "w");
    if (!file) {
        close(fd);
        throw std::runtime_error("certificate_write_failed");
    }
    const bool ok = PEM_write_PrivateKey(file, key, nullptr, nullptr, 0, nullptr, nullptr) == 1;
    fclose(file);
    if (!ok) throw std::runtime_error("certificate_write_failed");
}

void write_pem_certificate(const fs::path &path, X509 *certificate)
{
    const int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) throw std::runtime_error("certificate_write_failed");
    FILE *file = fdopen(fd, "w");
    if (!file) {
        close(fd);
        throw std::runtime_error("certificate_write_failed");
    }
    const bool ok = PEM_write_X509(file, certificate) == 1;
    fclose(file);
    if (!ok) throw std::runtime_error("certificate_write_failed");
}

void create_certificate(const fs::path &key_path, const fs::path &certificate_path)
{
    EVP_PKEY_CTX *key_context = EVP_PKEY_CTX_new_id(EVP_PKEY_EC, nullptr);
    EVP_PKEY *key = nullptr;
    X509 *certificate = nullptr;
    try {
        if (!key_context || EVP_PKEY_keygen_init(key_context) != 1 ||
            EVP_PKEY_CTX_set_ec_paramgen_curve_nid(key_context, NID_X9_62_prime256v1) != 1 ||
            EVP_PKEY_keygen(key_context, &key) != 1) {
            throw std::runtime_error("certificate_generation_failed");
        }
        certificate = X509_new();
        if (!certificate || X509_set_version(certificate, 2) != 1 ||
            ASN1_INTEGER_set(X509_get_serialNumber(certificate), 1) != 1 ||
            !X509_gmtime_adj(X509_get_notBefore(certificate), 0) ||
            !X509_gmtime_adj(X509_get_notAfter(certificate), 1825L * 24L * 60L * 60L) ||
            X509_set_pubkey(certificate, key) != 1) {
            throw std::runtime_error("certificate_generation_failed");
        }
        X509_NAME *name = X509_get_subject_name(certificate);
        if (!name || X509_NAME_add_entry_by_txt(name, "CN", MBSTRING_ASC,
                                                reinterpret_cast<const unsigned char *>("LILYGO UI"), -1, -1, 0) != 1 ||
            X509_set_issuer_name(certificate, name) != 1 ||
            X509_sign(certificate, key, EVP_sha256()) <= 0) {
            throw std::runtime_error("certificate_generation_failed");
        }
        write_pem_key(key_path, key);
        write_pem_certificate(certificate_path, certificate);
    } catch (...) {
        unlink(key_path.c_str());
        unlink(certificate_path.c_str());
        if (certificate) X509_free(certificate);
        if (key) EVP_PKEY_free(key);
        if (key_context) EVP_PKEY_CTX_free(key_context);
        throw;
    }
    X509_free(certificate);
    EVP_PKEY_free(key);
    EVP_PKEY_CTX_free(key_context);
}

Certificate load_certificate(const fs::path &state_dir)
{
    const fs::path key_path = state_dir / "device.key";
    const fs::path certificate_path = state_dir / "certificate.pem";
    const bool have_key = fs::exists(key_path);
    const bool have_certificate = fs::exists(certificate_path);
    if (!have_key || !have_certificate) {
        if (have_key || have_certificate || fs::exists(state_dir / "computers.json") ||
            fs::exists(state_dir / "device-id")) {
            throw std::runtime_error("device_identity_incomplete");
        }
        create_certificate(key_path, certificate_path);
    }
    FILE *file = fopen(certificate_path.c_str(), "r");
    if (!file) throw std::runtime_error("certificate_unavailable");
    X509 *certificate = PEM_read_X509(file, nullptr, nullptr, nullptr);
    fclose(file);
    if (!certificate) throw std::runtime_error("certificate_unavailable");
    const int der_size = i2d_X509(certificate, nullptr);
    if (der_size <= 0) {
        X509_free(certificate);
        throw std::runtime_error("certificate_unavailable");
    }
    std::vector<unsigned char> der(static_cast<size_t>(der_size));
    unsigned char *cursor = der.data();
    i2d_X509(certificate, &cursor);
    Certificate result;
    result.fingerprint = sha256(der.data(), der.size());
    result.context = SSL_CTX_new(TLS_server_method());
    if (!result.context || SSL_CTX_set_min_proto_version(result.context, TLS1_3_VERSION) != 1 ||
        SSL_CTX_use_certificate_file(result.context, certificate_path.c_str(), SSL_FILETYPE_PEM) != 1 ||
        SSL_CTX_use_PrivateKey_file(result.context, key_path.c_str(), SSL_FILETYPE_PEM) != 1 ||
        SSL_CTX_check_private_key(result.context) != 1) {
        X509_free(certificate);
        throw std::runtime_error("tls_setup_failed");
    }
    X509_free(certificate);
    return result;
}

bool private_address(const sockaddr_storage &address)
{
    if (address.ss_family == AF_INET) {
        const auto value = ntohl(reinterpret_cast<const sockaddr_in *>(&address)->sin_addr.s_addr);
        return (value & 0xff000000U) == 0x0a000000U || (value & 0xfff00000U) == 0xac100000U ||
               (value & 0xffff0000U) == 0xc0a80000U || (value & 0xff000000U) == 0x7f000000U ||
               (value & 0xffff0000U) == 0xa9fe0000U;
    }
    if (address.ss_family == AF_INET6) {
        const auto *bytes = reinterpret_cast<const unsigned char *>(
            &reinterpret_cast<const sockaddr_in6 *>(&address)->sin6_addr);
        return bytes[0] == 0xfc || bytes[0] == 0xfd || (bytes[0] == 0xfe && (bytes[1] & 0xc0) == 0x80) ||
               (std::all_of(bytes, bytes + 15, [](unsigned char byte) { return byte == 0; }) && bytes[15] == 1);
    }
    return false;
}

int make_tcp_listener(int family)
{
    const int fd = socket(family, SOCK_STREAM | kSocketCloexec, 0);
    if (fd < 0) return -1;
    int reuse = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof reuse);
    if (family == AF_INET6) {
        int only = 1;
        setsockopt(fd, IPPROTO_IPV6, IPV6_V6ONLY, &only, sizeof only);
        sockaddr_in6 address{};
        address.sin6_family = AF_INET6;
        address.sin6_addr = in6addr_any;
        address.sin6_port = htons(kPort);
        if (bind(fd, reinterpret_cast<sockaddr *>(&address), sizeof address) != 0) {
            close(fd);
            return -1;
        }
    } else {
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_ANY);
        address.sin_port = htons(kPort);
        if (bind(fd, reinterpret_cast<sockaddr *>(&address), sizeof address) != 0) {
            close(fd);
            return -1;
        }
    }
    if (listen(fd, 6) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

struct Peer {
    std::string name;
    std::string digest;
};

class Device {
public:
    Device() : policy_(policy_path())
    {
        const char *state_override = std::getenv("LILYGO_USE_STATE_DIR");
        state_dir_ = state_override && *state_override ? state_override : "/var/lib/lilygo-use";
        ensure_directory(state_dir_, 0700);
        ensure_directory(state_dir_ / "files", 0700);
        load_peers();
        certificate_ = load_certificate(state_dir_);
        device_id_ = load_device_id(state_dir_);
    }

    ~Device()
    {
        stop();
    }

    void start(int management_fd)
    {
        if (management_fd < 0) throw std::runtime_error("socket_activation_required");
        management_fd_ = management_fd;
        std::thread(&Device::serve_listener, this, management_fd_, std::string("management")).detach();
        if (!peers_.empty()) enable_lan();
    }

    void tick()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        expire_locked();
    }

    void stop()
    {
        if (stopping_.exchange(true)) return;
        std::vector<int> descriptors;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            descriptors = listeners_;
            if (management_fd_ >= 0) descriptors.push_back(management_fd_);
            if (pending_) {
                pending_->accepted = false;
                pending_->cv.notify_all();
            }
            stop_session_locked(std::nullopt);
        }
        for (const int fd : descriptors) {
            if (fd >= 0) {
                shutdown(fd, SHUT_RDWR);
                close(fd);
            }
        }
    }

    json_object *manage(json_object *request)
    {
        const std::string op = string_field(request, "op");
        const auto id = optional_string_field(request, "id");
        std::lock_guard<std::mutex> lock(mutex_);
        expire_locked();
        if (op == "enable") {
            enable_lan_locked();
            pair_until_ = Clock::now() + std::chrono::seconds(90);
        } else if (op == "approve" || op == "deny") {
            if (!pending_ || !id || *id != pending_->id) throw ControlError("stale_pair_request");
            pending_->accepted = op == "approve";
            pending_->cv.notify_all();
            pair_until_ = Clock::time_point{};
        } else if (op == "stop") {
            stop_session_locked(std::nullopt);
            pair_until_ = Clock::time_point{};
            if (pending_) {
                pending_->accepted = false;
                pending_->cv.notify_all();
            }
        } else if (op == "revoke") {
            if (!id || peers_.find(*id) == peers_.end()) throw ControlError("unknown_computer");
            peers_.erase(*id);
            save_peers_locked();
            stop_session_locked(*id);
        } else if (op != "status") {
            throw ControlError("invalid_management_action");
        }
        return status_json_locked();
    }

    std::string management_text(json_object *request)
    {
        Json status(manage(request));
        std::ostringstream output;
        output << "ok\n";
        json_object *window = nullptr;
        if (field(status.get(), "window", &window) && json_object_get_int64(window) > 0) {
            output << "window " << device_id_ << "\n";
        }
        json_object *active = nullptr;
        if (field(status.get(), "active", &active) && json_object_get_boolean(active)) output << "active\n";
        json_object *pending = nullptr;
        if (field(status.get(), "pending", &pending) && json_object_is_type(pending, json_type_object) &&
            json_object_object_length(pending) > 0) {
            output << "pending " << string_field(pending, "id") << " " << string_field(pending, "code") << " "
                   << string_field(pending, "name") << "\n";
        }
        json_object *computers = nullptr;
        if (field(status.get(), "computers", &computers) && json_object_is_type(computers, json_type_array)) {
            const size_t count = json_object_array_length(computers);
            for (size_t i = 0; i < count; ++i) {
                json_object *peer = json_object_array_get_idx(computers, i);
                output << "peer " << string_field(peer, "id") << " " << string_field(peer, "name") << "\n";
            }
        }
        return output.str();
    }

private:
    struct Pending {
        std::string id;
        std::string name;
        std::string code;
        Clock::time_point until;
        bool accepted = false;
        std::condition_variable cv;
    };

    struct CurrentView {
        std::string frame;
        Foreground state;
        std::string stamp;
        int width = 0;
        int height = 0;
        std::unordered_map<std::string, std::string> refs;
        std::unordered_map<std::string, std::string> targets;
    };

    struct FileTransfer {
        FileTransfer() = default;
        std::string id;
        bool upload = false;
        fs::path path;
        fs::path temporary;
        uint64_t size = 0;
        uint64_t offset = 0;
        std::string digest;
        bool overwrite = false;
        bool committed = false;
        std::optional<Foreground> desktop;
        int fd = -1;

        ~FileTransfer()
        {
            close_fd(fd);
            if (!temporary.empty() && !committed) {
                std::error_code error;
                fs::remove(temporary, error);
            }
        }
        FileTransfer(const FileTransfer &) = delete;
        FileTransfer &operator=(const FileTransfer &) = delete;
    };

    struct ActiveSession {
        std::string owner;
        std::string token;
        Clock::time_point deadline;
        std::optional<CurrentView> current;
        std::optional<FileTransfer> transfer;
    };

    fs::path state_dir_;
    AppPolicy policy_;
    Certificate certificate_;
    std::string device_id_;
    std::map<std::string, Peer> peers_;
    std::mutex mutex_;
    std::atomic<bool> stopping_{false};
    std::chrono::steady_clock::time_point pair_until_{};
    std::shared_ptr<Pending> pending_;
    std::optional<ActiveSession> active_;
    std::map<std::string, std::pair<std::string, int>> connections_;
    std::vector<int> listeners_;
    int management_fd_ = -1;
    int connection_count_ = 0;

    static fs::path policy_path()
    {
        const char *path = std::getenv("LILYGO_USE_CONFIG");
        return path && *path ? path : "/etc/lilygo-use/control.json";
    }

    void load_peers()
    {
        const fs::path path = state_dir_ / "computers.json";
        if (!fs::exists(path)) return;
        const Json peers = parse_json(read_file(path, 256 * 1024));
        if (!json_object_is_type(peers.get(), json_type_object)) throw std::runtime_error("invalid_peer_state");
        json_object_object_foreach(peers.get(), id, value)
        {
            if (!hex_string(id, 32) || !json_object_is_type(value, json_type_object)) {
                throw std::runtime_error("invalid_peer_state");
            }
            const std::string name = string_field(value, "name");
            const std::string digest = string_field(value, "digest");
            if (name.empty() || name.size() > 48 || !hex_string(digest, 64)) throw std::runtime_error("invalid_peer_state");
            peers_.emplace(id, Peer{name, digest});
        }
    }

    void save_peers_locked()
    {
        Json peers = object();
        for (const auto &[id, peer] : peers_) {
            Json value = object();
            add_string(value.get(), "name", peer.name);
            add_string(value.get(), "digest", peer.digest);
            add(peers.get(), id.c_str(), value.release());
        }
        atomic_write(state_dir_ / "computers.json", json_text(peers.get()), 0600);
    }

    void expire_locked()
    {
        const auto now = Clock::now();
        if (pending_ && pending_->until <= now) {
            pending_->accepted = false;
            pending_->cv.notify_all();
            pending_.reset();
        }
        if (active_ && active_->deadline <= now) {
            stop_session_locked(active_->owner);
        }
    }

    void enable_lan_locked()
    {
        if (!listeners_.empty()) return;
        const int ipv4 = make_tcp_listener(AF_INET);
        const int ipv6 = make_tcp_listener(AF_INET6);
        if (ipv4 < 0 && ipv6 < 0) throw ControlError("lan_unavailable");
        if (ipv4 >= 0) {
            listeners_.push_back(ipv4);
            std::thread(&Device::serve_listener, this, ipv4, std::string("lan")).detach();
        }
        if (ipv6 >= 0) {
            listeners_.push_back(ipv6);
            std::thread(&Device::serve_listener, this, ipv6, std::string("lan")).detach();
        }
    }

    void enable_lan()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        enable_lan_locked();
    }

    json_object *status_json_locked()
    {
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "device_id", device_id_);
        const auto now = Clock::now();
        const int64_t window = pair_until_ > now ?
                                   std::chrono::duration_cast<std::chrono::seconds>(pair_until_ - now).count() : 0;
        add_int(result.get(), "window", window);
        add_bool(result.get(), "active", active_.has_value());
        Json computers = array();
        for (const auto &[id, peer] : peers_) {
            Json value = object();
            add_string(value.get(), "id", id);
            add_string(value.get(), "name", peer.name);
            json_object_array_add(computers.get(), value.release());
        }
        add(result.get(), "computers", computers.release());
        Json pending = object();
        if (pending_) {
            add_string(pending.get(), "id", pending_->id);
            add_string(pending.get(), "name", pending_->name);
            add_string(pending.get(), "code", pending_->code);
        }
        add(result.get(), "pending", pending.release());
        return result.release();
    }

    void stop_session_locked(const std::optional<std::string> &owner)
    {
        if (active_ && (!owner || active_->owner == *owner)) {
            const std::string token = active_->token;
            active_.reset();
            for (const auto &[session, connection] : connections_) {
                if (session == token || !owner || connection.first == *owner) shutdown(connection.second, SHUT_RDWR);
            }
        }
    }

    bool authorized_locked(const std::string &owner, const std::string &credential) const
    {
        const auto found = peers_.find(owner);
        return found != peers_.end() && constant_time_equal(found->second.digest, sha256(credential));
    }

    void pair(Io &io, json_object *request)
    {
        const std::string name = string_field(request, "name");
        const std::string client_nonce = string_field(request, "nonce");
        if (name.empty() || name.size() > 48 || !std::all_of(name.begin(), name.end(), [](unsigned char c) { return std::isprint(c); }) ||
            !hex_string(client_nonce, 64)) {
            throw ControlError("invalid_pairing");
        }
        auto pending = std::make_shared<Pending>();
        const auto server_nonce_bytes = random_bytes(32);
        const std::string server_nonce = hex(server_nonce_bytes.data(), server_nonce_bytes.size());
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (pair_until_ <= Clock::now() || pending_ || peers_.size() >= 32) throw ControlError("pairing_closed");
            pending->name = name;
            pending->id = token_id();
            pending->until = std::min(pair_until_, Clock::now() + std::chrono::seconds(75));
            pending->code = pairing_code(certificate_.fingerprint, client_nonce, server_nonce);
            pending_ = pending;
        }
        Json compare = object();
        add_string(compare.get(), "status", "compare");
        add_string(compare.get(), "nonce", server_nonce);
        add_string(compare.get(), "device_id", device_id_);
        send_json(io, compare.get());
        std::unique_lock<std::mutex> lock(mutex_);
        pending->cv.wait_until(lock, pending->until, [&] { return pending_ != pending || pending->accepted || stopping_; });
        if (pending_ != pending || !pending->accepted || Clock::now() >= pending->until || stopping_) {
            if (pending_ == pending) pending_.reset();
            throw ControlError("pairing_not_approved");
        }
        const std::string credential = random_token();
        peers_[pending->id] = Peer{pending->name, sha256(credential)};
        save_peers_locked();
        pending_.reset();
        pair_until_ = Clock::time_point{};
        Json result = object();
        add_string(result.get(), "status", "paired");
        add_string(result.get(), "computer_id", pending->id);
        add_string(result.get(), "credential", credential);
        add_string(result.get(), "device", certificate_.fingerprint);
        add_string(result.get(), "device_id", device_id_);
        send_json(io, result.get());
    }

    static void send_json(Io &io, json_object *value)
    {
        const std::string text = json_text(value) + "\n";
        io.write_all(text.data(), text.size());
    }

    std::string read_request(Io &io, size_t limit)
    {
        const std::string line = io.line(limit);
        if (line.empty() || line.back() != '\n') throw ControlError("invalid_request");
        return line.substr(0, line.size() - 1);
    }

    static uint64_t transfer_size(json_object *request, const char *key)
    {
        const int64_t value = integer_field(request, key);
        if (value < 0) throw ControlError("invalid_file_size");
        return static_cast<uint64_t>(value);
    }

    static std::string transfer_id(json_object *request)
    {
        const std::string value = lower_ascii(string_field(request, "transfer_id"));
        if (!hex_string(value, 32)) throw ControlError("invalid_file_transfer");
        return value;
    }

    static void require_transfer_id(const FileTransfer &transfer, json_object *request)
    {
        if (transfer.id != transfer_id(request)) throw ControlError("invalid_file_transfer");
    }

    static Json transfer_ready(const FileTransfer &transfer)
    {
        Json result = object();
        add_string(result.get(), "status", "ready");
        add_string(result.get(), "transfer_id", transfer.id);
        add_string(result.get(), "direction", transfer.upload ? "upload" : "download");
        add_int(result.get(), "size", static_cast<int64_t>(transfer.size));
        add_int(result.get(), "offset", static_cast<int64_t>(transfer.offset));
        add_string(result.get(), "sha256", transfer.digest);
        return result;
    }

    Json file_upload_start(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "path", "size", "sha256"}) &&
            !exact_keys(request, {"op", "session", "path", "size", "sha256", "overwrite"})) {
            throw ControlError("invalid_request");
        }
        if (session.transfer) throw ControlError("file_transfer_busy");
        const auto raw = string_field(request, "path");
        const bool picture = picture_name(raw);
        const fs::path path = picture ? fs::path(raw) : safe_transfer_path(raw);
        const uint64_t size = transfer_size(request, "size");
        const std::string digest = lower_ascii(string_field(request, "sha256"));
        if (!hex_string(digest, 64)) throw ControlError("invalid_file_checksum");
        const bool overwrite = has_field(request, "overwrite") && boolean_field(request, "overwrite");
        std::optional<Foreground> desktop;
        struct stat info {};
        if (picture) {
            if (!size || size > kMaxPictureBytes) throw ControlError("invalid_file_size");
            if (!policy_.allowed(kLauncher)) throw ControlError("app_not_authorized");
            desktop = read_foreground();
            if (desktop->app != kLauncher) throw ControlError("home_required");
            if (!pictures_available()) throw ControlError("pictures_unavailable");
        } else if (lstat(path.c_str(), &info) == 0) {
            if (S_ISDIR(info.st_mode)) throw ControlError("file_path_unavailable");
            if (!overwrite) throw ControlError("file_exists");
        } else if (errno != ENOENT) {
            throw ControlError("file_path_unavailable");
        }
        const std::string id = token_id();
        const fs::path temporary = (picture ? state_dir_ / "files" : path.parent_path()) / (".lilygo-use-transfer-" + id);
        const int fd = open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd < 0) throw ControlError("file_write_failed");
        session.transfer.emplace();
        FileTransfer &transfer = *session.transfer;
        transfer.id = id;
        transfer.upload = true;
        transfer.desktop = std::move(desktop);
        transfer.path = path;
        transfer.temporary = temporary;
        transfer.size = size;
        transfer.digest = digest;
        transfer.overwrite = overwrite;
        transfer.fd = fd;
        return transfer_ready(transfer);
    }

    Json file_upload_chunk(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "transfer_id", "offset", "data"})) {
            throw ControlError("invalid_request");
        }
        if (!session.transfer || !session.transfer->upload) throw ControlError("file_transfer_not_active");
        FileTransfer &transfer = *session.transfer;
        require_transfer_id(transfer, request);
        const uint64_t offset = transfer_size(request, "offset");
        if (offset != transfer.offset) throw ControlError("file_transfer_offset");
        const auto bytes = decode_base64(string_field(request, "data"));
        if (bytes.size() > transfer.size - transfer.offset) throw ControlError("file_transfer_offset");
        try {
            write_all_fd(transfer.fd, bytes.data(), bytes.size());
        } catch (...) {
            throw ControlError("file_write_failed");
        }
        transfer.offset += bytes.size();
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "transfer_id", transfer.id);
        add_int(result.get(), "next_offset", static_cast<int64_t>(transfer.offset));
        return result;
    }

    Json file_upload_finish(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "transfer_id"})) throw ControlError("invalid_request");
        if (!session.transfer || !session.transfer->upload) throw ControlError("file_transfer_not_active");
        FileTransfer &transfer = *session.transfer;
        require_transfer_id(transfer, request);
        if (transfer.offset != transfer.size) throw ControlError("file_transfer_incomplete");
        if (fsync(transfer.fd) != 0) throw ControlError("file_write_failed");
        close_fd(transfer.fd);
        const std::string actual = sha256_file(transfer.temporary);
        if (actual != transfer.digest) throw ControlError("file_checksum_mismatch");
        if (transfer.desktop) {
            if (!same_state(*transfer.desktop, read_foreground())) throw ControlError("stale_observation");
            import_picture(*transfer.desktop, transfer.temporary, transfer.path.filename(), transfer.size,
                           transfer.digest, transfer.overwrite);
            // The user copy has committed. The session still owns its temporary file.
        } else {
            struct stat info {};
            if (!transfer.overwrite && lstat(transfer.path.c_str(), &info) == 0) throw ControlError("file_exists");
            if (rename(transfer.temporary.c_str(), transfer.path.c_str()) != 0) throw ControlError("file_write_failed");
            transfer.committed = true;
        }
        const std::string path = transfer.path.string();
        const uint64_t size = transfer.size;
        const std::string digest = transfer.digest;
        const std::string id = transfer.id;
        session.transfer.reset();
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "transfer_id", id);
        add_string(result.get(), "path", path);
        add_int(result.get(), "size", static_cast<int64_t>(size));
        add_string(result.get(), "sha256", digest);
        return result;
    }

    Json file_download_start(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "path"})) throw ControlError("invalid_request");
        if (session.transfer) throw ControlError("file_transfer_busy");
        const fs::path path = safe_transfer_path(string_field(request, "path"));
        const int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
        if (fd < 0) throw ControlError(errno == ENOENT ? "file_not_found" : "file_open_failed");
        struct stat info {};
        if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode)) {
            close(fd);
            throw ControlError("file_not_regular");
        }
        if (info.st_size < 0) {
            close(fd);
            throw ControlError("file_size_unavailable");
        }
        std::string digest;
        try {
            digest = sha256_fd(fd);
            if (lseek(fd, 0, SEEK_SET) < 0) throw ControlError("file_read_failed");
        } catch (...) {
            close(fd);
            throw;
        }
        session.transfer.emplace();
        FileTransfer &transfer = *session.transfer;
        transfer.id = token_id();
        transfer.path = path;
        transfer.size = static_cast<uint64_t>(info.st_size);
        transfer.digest = digest;
        transfer.fd = fd;
        return transfer_ready(transfer);
    }

    Json file_download_chunk(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "transfer_id", "offset", "length"})) {
            throw ControlError("invalid_request");
        }
        if (!session.transfer || session.transfer->upload) throw ControlError("file_transfer_not_active");
        FileTransfer &transfer = *session.transfer;
        require_transfer_id(transfer, request);
        const uint64_t offset = transfer_size(request, "offset");
        const uint64_t length = transfer_size(request, "length");
        if (length == 0 || length > kTransferChunkSize || offset != transfer.offset || offset >= transfer.size) {
            throw ControlError("file_transfer_offset");
        }
        std::vector<unsigned char> bytes(static_cast<size_t>(std::min<uint64_t>(length, transfer.size - offset)));
        size_t read = 0;
        while (read < bytes.size()) {
            const ssize_t count = pread(transfer.fd, bytes.data() + read, bytes.size() - read,
                                        static_cast<off_t>(offset + read));
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) throw ControlError("file_read_failed");
            read += static_cast<size_t>(count);
        }
        transfer.offset += bytes.size();
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "transfer_id", transfer.id);
        add_int(result.get(), "offset", static_cast<int64_t>(offset));
        add_int(result.get(), "next_offset", static_cast<int64_t>(transfer.offset));
        add_bool(result.get(), "done", transfer.offset == transfer.size);
        add_string(result.get(), "data", base64(bytes.data(), bytes.size()));
        return result;
    }

    Json file_download_finish(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "transfer_id"})) throw ControlError("invalid_request");
        if (!session.transfer || session.transfer->upload) throw ControlError("file_transfer_not_active");
        FileTransfer &transfer = *session.transfer;
        require_transfer_id(transfer, request);
        if (transfer.offset != transfer.size) throw ControlError("file_transfer_incomplete");
        if (lseek(transfer.fd, 0, SEEK_SET) < 0 || sha256_fd(transfer.fd) != transfer.digest) {
            throw ControlError("file_checksum_mismatch");
        }
        const std::string path = transfer.path.string();
        const uint64_t size = transfer.size;
        const std::string digest = transfer.digest;
        const std::string id = transfer.id;
        session.transfer.reset();
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "transfer_id", id);
        add_string(result.get(), "path", path);
        add_int(result.get(), "size", static_cast<int64_t>(size));
        add_string(result.get(), "sha256", digest);
        return result;
    }

    Json file_transfer_abort(ActiveSession &session, json_object *request)
    {
        if (!exact_keys(request, {"op", "session", "transfer_id"})) throw ControlError("invalid_request");
        if (!session.transfer) throw ControlError("file_transfer_not_active");
        require_transfer_id(*session.transfer, request);
        const std::string id = session.transfer->id;
        session.transfer.reset();
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "transfer_id", id);
        add_bool(result.get(), "aborted", true);
        return result;
    }

    Json file_operation(ActiveSession &session, json_object *request)
    {
        const std::string op = string_field(request, "op");
        if (op == "file_upload_start") return file_upload_start(session, request);
        if (op == "file_upload_chunk") return file_upload_chunk(session, request);
        if (op == "file_upload_finish") return file_upload_finish(session, request);
        if (op == "file_download_start") return file_download_start(session, request);
        if (op == "file_download_chunk") return file_download_chunk(session, request);
        if (op == "file_download_finish") return file_download_finish(session, request);
        if (op == "file_transfer_abort") return file_transfer_abort(session, request);
        throw ControlError("invalid_or_unauthorized_action");
    }

    void describe_session(json_object *result) const
    {
        policy_.describe(result);
        Json capabilities = array();
        for (const char *capability : {"list_apps", "observe", "open_app", "home", "tap", "swipe", "type_text", "tree",
                                       "file_upload", "file_download"}) {
            json_object_array_add(capabilities.get(), json_object_new_string(capability));
        }
        if (policy_.allowed(kLauncher) && pictures_available())
            json_object_array_add(capabilities.get(), json_object_new_string("pictures_upload"));
        add(result, "capabilities", capabilities.release());
    }

    Json execute_locked(const std::string &owner, json_object *request)
    {
        const std::string op = string_field(request, "op");
        expire_locked();
        if (op == "connect" && exact_keys(request, {"op"})) {
            if (active_) throw ControlError("board_busy");
            Json result = object();
            describe_session(result.get());
            active_.emplace();
            active_->owner = owner;
            active_->token = random_token();
            active_->deadline = Clock::now() + std::chrono::seconds(kSessionLifetimeSeconds);
            add_string(result.get(), "status", "ok");
            add_string(result.get(), "session", active_->token);
            add_int(result.get(), "expires_in", kSessionLifetimeSeconds);
            return result;
        }
        if (!active_ || active_->owner != owner || !has_field(request, "session") ||
            !constant_time_equal(string_field(request, "session"), active_->token)) {
            throw ControlError("no_session");
        }
        active_->deadline = Clock::now() + std::chrono::seconds(kSessionLifetimeSeconds);
        if (op == "disconnect") {
            active_.reset();
            return make_status("ok", true);
        }
        if (op == "list_apps" && exact_keys(request, {"op", "session"})) {
            Json result = make_status("ok");
            describe_session(result.get());
            return result;
        }
        if (op == "observe") return observe_locked();
        if (op.rfind("file_", 0) == 0) return file_operation(*active_, request);
        const auto current = active_->current;
        active_->current.reset();
        if (!current || !has_field(request, "frame_id") || string_field(request, "frame_id") != current->frame ||
            !same_state(read_foreground(), current->state)) {
            return fresh_locked("stale_observation");
        }
        try {
            const std::string command = command_for(request, *current);
            const NativeReply reply = native_call(current->state, command, true);
            Json result = object();
            add_string(result.get(), "status", string_field(reply.meta.get(), "status"));
            add_string(result.get(), "action", "dispatched");
            add_string(result.get(), "verification", "observe_again");
            return result;
        } catch (const ControlError &error) {
            if (error.code() == "stale_observation") return fresh_locked(error.code());
            if (error.code() == "unknown") return make_status("unknown", false, "unknown", "observe_again");
            throw;
        }
    }

    Json make_status(const std::string &status, bool disconnected = false, const char *action = nullptr,
                     const char *verification = nullptr)
    {
        Json result = object();
        add_string(result.get(), "status", status);
        if (disconnected) add_bool(result.get(), "disconnected", true);
        if (action) add_string(result.get(), "action", action);
        if (verification) add_string(result.get(), "verification", verification);
        return result;
    }

    bool same_state(const Foreground &a, const Foreground &b) const
    {
        return a.epoch == b.epoch && a.parent == b.parent && a.pid == b.pid && a.uid == b.uid && a.app == b.app &&
               a.orientation == b.orientation && a.generation == b.generation;
    }

    Json observe_locked()
    {
        active_->current.reset();
        const Foreground state = read_foreground();
        if (!policy_.allowed(state.app)) throw ControlError("app_not_authorized");
        auto native = native_call(state, "OBS", false);
        if (!same_state(state, read_foreground()) || string_field(native.meta.get(), "app_id") != state.app ||
            integer_field(native.meta.get(), "pid") != state.pid) {
            throw ControlError("stale_observation");
        }
        const int width = static_cast<int>(integer_field(native.meta.get(), "width"));
        const int height = static_cast<int>(integer_field(native.meta.get(), "height"));
        if ((width > height) != (state.orientation == "landscape")) throw ControlError("stale_observation");
        const int pixel_width = static_cast<int>(integer_field(native.meta.get(), "pixel_width"));
        const int pixel_height = static_cast<int>(integer_field(native.meta.get(), "pixel_height"));
        const int rotation = static_cast<int>(integer_field(native.meta.get(), "pixel_rotation"));
        const bool transpose = rotation == 90 || rotation == 270;
        if ((transpose ? pixel_height : pixel_width) != width || (transpose ? pixel_width : pixel_height) != height) {
            throw ControlError("capture_unsupported");
        }
        const auto png = png_rgb(native.pixels, pixel_width, pixel_height, rotation);
        const std::string frame = hex(random_bytes(16).data(), 16);
        json_object *native_nodes = nullptr;
        if (!field(native.meta.get(), "nodes", &native_nodes) || !json_object_is_type(native_nodes, json_type_array)) {
            throw ControlError("protocol_error");
        }
        Json nodes = array();
        CurrentView view;
        view.frame = frame;
        view.state = state;
        view.stamp = string_field(native.meta.get(), "stamp");
        view.width = width;
        view.height = height;
        for (size_t i = 0; i < json_object_array_length(native_nodes); ++i) {
            json_object *item = json_object_array_get_idx(native_nodes, i);
            if (!json_object_is_type(item, json_type_object)) throw ControlError("protocol_error");
            const std::string native_ref = string_field(item, "ref");
            const std::string ref = frame + "." + native_ref;
            view.refs.emplace(ref, native_ref);
            json_object *copy = json_object_get(item);
            add_string(copy, "ref", ref);
            json_object *parent = nullptr;
            if (field(item, "parent", &parent) && json_object_is_type(parent, json_type_string) &&
                json_object_get_string_len(parent) > 0) {
                add_string(copy, "parent", frame + "." + std::string(json_object_get_string(parent)));
            } else {
                add(copy, "parent", json_object_new_null());
            }
            json_object *app_id = nullptr;
            if (state.app == kLauncher && field(item, "app_id", &app_id) && json_object_is_type(app_id, json_type_string)) {
                const std::string target = string_field(item, "app_id");
                view.targets.emplace(ref, target);
                add_bool(copy, "tappable", policy_.installed(target));
            }
            json_object_array_add(nodes.get(), copy);
        }
        active_->current = view;
        Json result = object();
        add_string(result.get(), "status", "ok");
        add_string(result.get(), "frame_id", frame);
        add_string(result.get(), "foreground", state.app);
        add_string(result.get(), "control_mode", json_object_array_length(native_nodes) ? "native" : "coordinate");
        add_string(result.get(), "generation", state.generation);
        add_string(result.get(), "orientation", state.orientation);
        add_int(result.get(), "width", width);
        add_int(result.get(), "height", height);
        json_object *source = nullptr;
        if (!field(native.meta.get(), "source", &source) || !json_object_is_type(source, json_type_string)) {
            throw ControlError("protocol_error");
        }
        add_string(result.get(), "source", json_object_get_string(source));
        json_object *format = nullptr;
        if (!field(native.meta.get(), "pixel_format", &format) || !json_object_is_type(format, json_type_string)) {
            throw ControlError("protocol_error");
        }
        add_string(result.get(), "pixel_format", json_object_get_string(format));
        add(result.get(), "nodes", nodes.release());
        add_string(result.get(), "png", base64(png.data(), png.size()));
        add_string(result.get(), "sha256", sha256(png.data(), png.size()));
        add_string(result.get(), "verification", "observed");
        return result;
    }

    Json fresh_locked(const std::string &code)
    {
        try {
            Json observed = observe_locked();
            Json result = object();
            add_string(result.get(), "status", code);
            add_string(result.get(), "action", "not_dispatched");
            add(result.get(), "observation", observed.release());
            return result;
        } catch (const ControlError &error) {
            return make_status(error.code(), false, "not_dispatched");
        }
    }

    std::string command_for(json_object *request, const CurrentView &view)
    {
        const std::string op = string_field(request, "op");
        const std::string frame = string_field(request, "frame_id");
        if (frame != view.frame) throw ControlError("stale_observation");
        auto native_ref = [&]() {
            const std::string ref = string_field(request, "ref");
            const auto found = view.refs.find(ref);
            if (found == view.refs.end()) throw ControlError("stale_observation");
            return found->second;
        };
        if (op == "home" && exact_keys(request, {"op", "session", "frame_id"})) return "HOME " + view.stamp;
        if (op == "open_app" && exact_keys(request, {"op", "session", "frame_id", "app_id"})) {
            const std::string app = string_field(request, "app_id");
            if (!policy_.installed(app)) throw ControlError("invalid_or_unauthorized_action");
            if (view.state.app != kLauncher) throw ControlError("home_required");
            return "OPEN " + view.stamp + " " + app;
        }
        if (op == "tap" && exact_keys(request, {"op", "session", "frame_id", "ref"})) {
            const std::string ref = string_field(request, "ref");
            const std::string native = native_ref();
            const auto target = view.targets.find(ref);
            if (target != view.targets.end() && !policy_.installed(target->second))
                throw ControlError("invalid_or_unauthorized_action");
            return target == view.targets.end() ? "TAP " + view.stamp + " " + native : "OPEN " + view.stamp + " " + target->second;
        }
        if (op == "tap" && exact_keys(request, {"op", "session", "frame_id", "x", "y"})) {
            const int64_t x = integer_field(request, "x");
            const int64_t y = integer_field(request, "y");
            if (x < 0 || y < 0 || x >= view.width || y >= view.height) throw ControlError("invalid_point");
            return "TAP " + view.stamp + " " + std::to_string(x) + " " + std::to_string(y);
        }
        if (op == "swipe" && exact_keys(request, {"op", "session", "frame_id", "x", "y", "to_x", "to_y", "duration_ms"})) {
            const int64_t x = integer_field(request, "x");
            const int64_t y = integer_field(request, "y");
            const int64_t to_x = integer_field(request, "to_x");
            const int64_t to_y = integer_field(request, "to_y");
            const int64_t duration = integer_field(request, "duration_ms");
            if (x < 0 || y < 0 || to_x < 0 || to_y < 0 || x >= view.width || to_x >= view.width ||
                y >= view.height || to_y >= view.height) throw ControlError("invalid_point");
            if (duration < 40 || duration > 1500) throw ControlError("invalid_duration");
            return "SWIPE " + view.stamp + " " + std::to_string(x) + " " + std::to_string(y) + " " +
                   std::to_string(to_x) + " " + std::to_string(to_y) + " " + std::to_string(duration);
        }
        if (op == "type_text" && exact_keys(request, {"op", "session", "frame_id", "ref", "backspace"}) &&
            boolean_field(request, "backspace")) {
            return "TEXT " + view.stamp + " " + native_ref() + " BACKSPACE";
        }
        if (op == "type_text" && exact_keys(request, {"op", "session", "frame_id", "ref", "text"})) {
            const std::string text = string_field(request, "text");
            if (!valid_input(text)) throw ControlError("invalid_text");
            return "TEXT " + view.stamp + " " + native_ref() + " " + hex(reinterpret_cast<const unsigned char *>(text.data()), text.size());
        }
        throw ControlError("invalid_or_unauthorized_action");
    }

    void register_connection_locked(const std::string &session, const std::string &owner, int fd)
    {
        connections_[session] = {owner, fd};
    }

    void unregister_connection(const std::string &session)
    {
        std::lock_guard<std::mutex> lock(mutex_);
        connections_.erase(session);
    }

    bool acquire_connection_slot()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (connection_count_ >= kMaxConnections) return false;
        ++connection_count_;
        return true;
    }

    void release_connection_slot()
    {
        std::lock_guard<std::mutex> lock(mutex_);
        --connection_count_;
    }

    void serve_listener(int listener, const std::string &kind)
    {
        while (!stopping_) {
            pollfd descriptor{listener, POLLIN, 0};
            const int ready = poll(&descriptor, 1, 1000);
            if (ready <= 0) continue;
            sockaddr_storage peer{};
            socklen_t length = sizeof peer;
            const int fd = accept_cloexec(listener, reinterpret_cast<sockaddr *>(&peer), &length);
            if (fd < 0) continue;
            if (!acquire_connection_slot()) {
                close(fd);
                continue;
            }
            std::thread(&Device::connection, this, fd, peer, kind).detach();
        }
    }

    void connection(int fd, sockaddr_storage peer, const std::string &kind)
    {
        std::unique_ptr<Io> io;
        try {
            set_timeout(fd, 8);
            if (kind == "lan") {
                if (!private_address(peer)) throw ControlError("unauthorized");
                SSL *ssl = SSL_new(certificate_.context);
                if (!ssl) throw std::runtime_error("tls_setup_failed");
                BIO *bio = BIO_new_socket(fd, BIO_NOCLOSE);
                if (!bio) {
                    SSL_free(ssl);
                    throw std::runtime_error("tls_setup_failed");
                }
                SSL_set_bio(ssl, bio, bio);
                if (SSL_accept(ssl) != 1) {
                    SSL_free(ssl);
                    close(fd);
                    fd = -1;
                    throw std::runtime_error("tls_handshake_failed");
                }
                io = std::make_unique<Io>(fd, ssl);
                handle_lan(*io);
            } else {
                PeerCredentials credentials;
                if (kind != "management" || !peer_credentials(fd, credentials) || credentials.uid != 0) {
                    throw ControlError("unauthorized");
                }
                io = std::make_unique<Io>(fd);
                handle_management(*io);
            }
        } catch (const ControlError &error) {
            if (io) {
                try {
                    Json result = object();
                    add_string(result.get(), "status", error.code());
                    send_json(*io, result.get());
                } catch (...) {
                }
            } else if (fd >= 0) {
                close(fd);
            }
        } catch (...) {
            if (!io && fd >= 0) close(fd);
        }
        release_connection_slot();
    }

    void handle_management(Io &io)
    {
        const std::string line = read_request(io, kManagementLimit);
        if (line.rfind("MANAGE ", 0) == 0) {
            const auto words = split_words(line);
            if (words.size() < 2 || words.size() > 3) throw ControlError("invalid_request");
            Json request = object();
            add_string(request.get(), "op", words[1]);
            if (words.size() == 3) add_string(request.get(), "id", words[2]);
            const std::string response = management_text(request.get());
            io.write_all(response.data(), response.size());
            return;
        }
        Json request = parse_json(line);
        Json response(manage(request.get()));
        send_json(io, response.get());
    }

    void handle_lan(Io &io)
    {
        Json first = parse_json(read_request(io, kRequestLimit));
        if (string_field(first.get(), "op") == "identify") {
            if (!exact_keys(first.get(), {"op"})) throw ControlError("invalid_request");
            Json result = object();
            add_string(result.get(), "status", "identified");
            add_string(result.get(), "device_id", device_id_);
            send_json(io, result.get());
            first = parse_json(read_request(io, kRequestLimit));
        }
        if (string_field(first.get(), "op") == "pair") {
            pair(io, first.get());
            return;
        }
        if (!exact_keys(first.get(), {"op", "computer_id", "credential"}) || string_field(first.get(), "op") != "auth") {
            throw ControlError("unauthorized");
        }
        const std::string owner = string_field(first.get(), "computer_id");
        const std::string credential = string_field(first.get(), "credential");
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (!authorized_locked(owner, credential)) throw ControlError("unauthorized");
        }
        Json authenticated = object();
        add_string(authenticated.get(), "status", "authenticated");
        send_json(io, authenticated.get());
        set_timeout(io.fd(), kSessionLifetimeSeconds + 1);
        handle_session(io, owner, credential);
    }

    void handle_session(Io &io, const std::string &owner, const std::string &credential)
    {
        Json connect_request = parse_json(read_request(io, kRequestLimit));
        if (!exact_keys(connect_request.get(), {"op"}) || string_field(connect_request.get(), "op") != "connect")
            throw ControlError("connect_required");
        Json connected;
        std::string session;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (!authorized_locked(owner, credential)) throw ControlError("revoked");
            connected = execute_locked(owner, connect_request.get());
            session = string_field(connected.get(), "session");
            register_connection_locked(session, owner, io.fd());
        }
        try {
            send_json(io, connected.get());
            while (!stopping_) {
                Json request = parse_json(read_request(io, kRequestLimit));
                add_string(request.get(), "session", session);
                Json response;
                try {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (!authorized_locked(owner, credential)) throw ControlError("revoked");
                    response = execute_locked(owner, request.get());
                } catch (const ControlError &error) {
                    response = make_status(error.code(), false, error.code() == "unknown" ? "unknown" : "not_dispatched");
                }
                send_json(io, response.get());
                const std::string status = string_field(response.get(), "status");
                if (status == "sensitive_screen") {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (active_ && active_->token == session) active_.reset();
                }
                if (has_field(response.get(), "disconnected") || status == "no_session" || status == "sensitive_screen" ||
                    status == "revoked") break;
            }
        } catch (...) {
            std::lock_guard<std::mutex> lock(mutex_);
            if (active_ && active_->token == session) active_.reset();
            connections_.erase(session);
            throw;
        }
        unregister_connection(session);
    }
};

std::atomic<bool> g_stop{false};

void signal_handler(int)
{
    g_stop.store(true);
}

int inherited_socket(const char *name, int index)
{
    const char *pid_text = std::getenv("LISTEN_PID");
    const char *names_text = std::getenv("LISTEN_FDNAMES");
    if (!pid_text || !names_text || std::stol(pid_text) != getpid()) return -1;
    std::vector<std::string> names;
    std::string value = names_text;
    size_t start = 0;
    while (start <= value.size()) {
        const size_t end = value.find(':', start);
        names.push_back(value.substr(start, end == std::string::npos ? std::string::npos : end - start));
        if (end == std::string::npos) break;
        start = end + 1;
    }
    if (index >= static_cast<int>(names.size()) || names[index] != name) return -1;
    return 3 + index;
}

int management_client(int argc, char **argv)
{
    if (argc < 2) return 2;
    int fd = socket(AF_UNIX, SOCK_STREAM | kSocketCloexec, 0);
    if (fd < 0) return 1;
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    const std::string path = kManagementSocket;
    memcpy(address.sun_path, path.data(), path.size() + 1);
    if (connect(fd, reinterpret_cast<sockaddr *>(&address), sizeof address) != 0) {
        close(fd);
        return 1;
    }
    Json request = object();
    add_string(request.get(), "op", argv[1]);
    if (argc >= 3) add_string(request.get(), "id", argv[2]);
    Io io(fd);
    const std::string text = json_text(request.get()) + "\n";
    io.write_all(text.data(), text.size());
    try {
        const std::string result = io.line(kResponseLimit);
        fputs(result.c_str(), stdout);
    } catch (...) {
        return 1;
    }
    return 0;
}

}  // namespace

int lilygo_use_service_main(int argc, char **argv)
{
    if (argc >= 2 && std::string(argv[1]) != "serve") return management_client(argc, argv);
    if (argc < 2 || std::string(argv[1]) != "serve") return 2;
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, signal_handler);
    signal(SIGINT, signal_handler);
    umask(0077);
    try {
        Device device;
        const int management_fd = inherited_socket("management", 0);
        device.start(management_fd);
        while (!g_stop.load()) {
            device.tick();
            std::this_thread::sleep_for(std::chrono::seconds(1));
        }
        return 0;
    } catch (const std::exception &error) {
        fprintf(stderr, "lilygo-use: %s\n", error.what());
        return 1;
    }
}

#ifndef LILYGO_USE_TESTING
int main(int argc, char **argv)
{
    return lilygo_use_service_main(argc, argv);
}
#endif
