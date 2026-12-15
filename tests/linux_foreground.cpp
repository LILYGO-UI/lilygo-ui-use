// Disposable Linux package-test fixture, never installed by the project.
#include <arpa/inet.h>
#include <cassert>
#include <cstddef>
#include <cstring>
#include <fstream>
#include <string>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

int main(int argc, char **argv)
{
    assert(argc >= 3 && std::string(argv[1]) == "--app-id" && geteuid() != 0);
    const auto pid = std::to_string(getpid());
    const auto name = "lilygo-ui.control.v1." + pid;
    const int listener = socket(AF_UNIX, SOCK_STREAM, 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path + 1, name.data(), name.size());
    assert(bind(listener, reinterpret_cast<sockaddr *>(&addr), offsetof(sockaddr_un, sun_path) + 1 + name.size()) == 0);
    assert(listen(listener, 2) == 0);
    alarm(15);
    assert(write(STDOUT_FILENO, "ready\n", 6) == 6);
    for (int i = 0; i < 2; ++i) {
        int fd = accept(listener, nullptr, nullptr);
        assert(fd >= 0);
        std::string command;
        char c;
        while (read(fd, &c, 1) == 1 && c != '\n') command += c;
        std::string body, pixels;
        if (i == 0) {
            assert(command == "OBS");
            body = "{\"status\":\"ok\",\"app_id\":\"" + std::string(argv[2]) + "\",\"pid\":" + pid +
                   R"(,"width":2,"height":3,"pixel_width":2,"pixel_height":3,"pixel_rotation":0,"source":"fixture","pixel_format":"RGB888","stamp":"1-1","nodes":[{"ref":"n1","name":"edit","focused":true}]})";
            pixels.resize(18);
        } else {
            assert(command == "TEXT 1-1 n1 e58c97e4baac");
            body = R"({"status":"dispatched"})";
        }
        uint32_t lengths[] = {htonl(body.size()), htonl(pixels.size())};
        std::string message(reinterpret_cast<char *>(lengths), sizeof lengths);
        message += body + pixels;
        assert(write(fd, message.data(), message.size()) == ssize_t(message.size()));
        close(fd);
    }
    close(listener);
}
