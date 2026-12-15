// Exercise the shipped parser and manifest discovery, not a parallel mock policy.
#define LILYGO_USE_TESTING
#include "../device/cpp/device_service.cpp"
#include <cassert>

int main(int argc, char **argv)
{
    assert(argc == 2);
    const auto root = fs::canonical(fs::temp_directory_path()) / ("lilygo-policy-" + token_id());
    const auto manifests = root / "share/launcher/apps";
    const auto bin = root / "bin";
    fs::create_directories(manifests);
    fs::create_directories(bin);
    const auto config = root / "control.json";
    const std::string id = "cc.lilygo.ui.NewDemo";
    auto manifest = manifests / (id + ".json");
    auto entries = [](const AppPolicy &policy) {
        auto result = object();
        policy.describe(result.get());
        assert(string_field(result.get(), "app_policy") == "denylist");
        return json_text(result.get());
    };
    AppPolicy defaults(argv[1], manifests, bin);
    assert(defaults.allowed(id) && defaults.allowed(kLauncher));
    assert(!defaults.allowed("cc.lilygo.ui../foo") && !defaults.allowed("test"));
    assert(!defaults.installed(id));
    std::ofstream(manifest) << R"({"schema_version":2,"id":"cc.lilygo.ui.NewDemo","name":"New demo","executable":"../../../bin/demo"})";
    std::ofstream(bin / "demo") << "test";
    assert(!defaults.installed(id));
    fs::permissions(bin / "demo", fs::perms::owner_exec, fs::perm_options::add);
    struct stat binary{};
    assert(stat((bin / "demo").c_str(), &binary) == 0);
    const auto image = root / "control-image";
    const auto state = split_words("7 123 456 cc.lilygo.ui.NewDemo portrait");
    std::ofstream(image) << "7 123 456 cc.lilygo.ui.NewDemo portrait 891 " << binary.st_dev << " " << binary.st_ino << "\n";
    assert(trusted_child_image(image, state, "891", binary, geteuid()));
    assert(!trusted_child_image(image, state, "892", binary, geteuid()));
    auto stale = state;
    stale[0] = "8";
    assert(!trusted_child_image(image, stale, "891", binary, geteuid()));
    ++binary.st_ino;
    assert(!trusted_child_image(image, state, "891", binary, geteuid()));
    --binary.st_ino;
    fs::permissions(image, fs::perms::others_write, fs::perm_options::add);
    assert(!trusted_child_image(image, state, "891", binary, geteuid()));
    std::ofstream(manifests / "cc.lilygo.ui.Broken.json") << "{bad";
    fs::copy_file(manifest, manifests / "cc.lilygo.ui.Other.json");
    const auto list = entries(defaults);
    assert(list.find(id) != std::string::npos && list.find("New demo") != std::string::npos);
    assert(list.find("Other") == std::string::npos && list.find("Broken") == std::string::npos);
    std::ofstream(config) << R"({"blocked_apps":["cc.lilygo.ui.NewDemo"]})";
    AppPolicy restricted(config, manifests, bin);
    assert(!restricted.allowed(id) && !restricted.installed(id));
    assert(entries(restricted).find(id) == std::string::npos);
    assert(restricted.allowed("cc.lilygo.ui.FutureApp"));
    fs::remove(manifest);
    assert(entries(defaults).find(id) == std::string::npos);
    for (auto invalid : {R"({"apps":[]})", R"({"blocked_apps":false})", R"({"blocked_apps":[null]})",
                         R"({"blocked_apps":["*"]})", R"({"blocked_apps":["cc.lilygo.ui.Bad\u0000ID"]})",
                         R"({"blocked_apps":[],"unknown":true})", R"({"blocked_apps":[]}junk)"}) {
        std::ofstream(config) << invalid;
        try { AppPolicy bad(config); assert(false); } catch (const std::runtime_error &) {}
    }
    assert(valid_input(u8"北京，地图") && !valid_input("\n") && !valid_input("\xc2\x80"));
    assert(!valid_input(std::string(1025, 'a')));
    assert(!picture_name("/var/lib/lilygo-use/files/logo.png"));
    for (auto path : {"/Pictures/LilyGo_logo.png", "/Pictures/IMG.JPG", "/Pictures/a.Jpeg", u8"/Pictures/测试 1.ppm"})
        assert(picture_name(path));
    for (auto path : {"/Pictures/", "/Pictures/../a.png", "/Pictures/sub/a.png", "/Pictures/.hidden.png",
                      "/Pictures//a.png", "/Pictures/a\\b.png", "/Pictures/a\nb.png", "/Pictures/a.sh"}) {
        try { picture_name(path); assert(false); } catch (const ControlError &) {}
    }
    try { safe_transfer_path("/Pictures/secret.png"); assert(false); }
    catch (const ControlError &error) { assert(error.code() == "file_path_not_allowed"); }
    setenv("LILYGO_USE_FILE_ROOT", root.c_str(), 1);
    assert(!pictures_available());
    unsetenv("LILYGO_USE_FILE_ROOT");
    fs::remove_all(root);
}
