// Exercise the upstream clean-room fixture only. Never stage it as an OS resource.
#include "cleanroom_sibling_mtlb_fixture.hpp"
#include <fstream>
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    using namespace nm_test_fixture;
    const auto data = build_synthetic_mtlb({
        {"fragment_main", 1, kBcCallerVisRef, sizeof(kBcCallerVisRef), true},
        {"ColorConvert_f32", 4, kBcSiblingV1, sizeof(kBcSiblingV1), true},
        {"ScaleAlpha", 4, kBcTransitiveHelper, sizeof(kBcTransitiveHelper), true}
    });
    std::ofstream file(argv[1], std::ios::binary);
    file.write(reinterpret_cast<const char*>(data.data()), data.size());
    return file.close(), file.fail();
}
