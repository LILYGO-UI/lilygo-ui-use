// Optional integration check compiled only when the Gallery model is mounted.
#include "pages/gallery/gallery_model.hpp"
#include <cassert>
#include <cstdio>
#include <fstream>

int main()
{
    GalleryModel model;
    model.reload();
    assert(model.items().size() == 1 && model.select(0));
    const auto *item = model.selected_item();
    assert(item && item->filename == "LilyGo_logo.png" && item->source == GallerySource::pictures);
    assert(item->kind == GalleryMediaKind::photo && std::ifstream(item->photo_path).good());
    std::printf("Gallery scan PASS: %s (%llu bytes)\n", item->filename.c_str(), (unsigned long long)item->size_bytes);
}
