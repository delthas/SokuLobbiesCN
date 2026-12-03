#pragma once

namespace LobbyShortcuts {

enum class Page { Home, Emotes, QuickMessages, ChatPopup, Options, RatingCards, Count };

// Visibility is separate from the current page: hiding preserves the path,
// while Back changes the path. Nested options keep their own cursor and page.
struct Navigation {
    bool visible = false;
    Page page = Page::Home;

    bool directQuick = false;
    Page currentPage() const { return directQuick ? Page::QuickMessages : page; }

    void toggle() {
        if (directQuick) {
            directQuick = false;
            visible = true;
        } else
            visible = !visible;
    }

    void toggleQuick() {
        if (directQuick) {
            hide();
        } else {
            directQuick = true;
            visible = true;
        }
    }

    void hide() {
        visible = false;
        directQuick = false;
    }
    void enter(Page next) { page = next; }
    void back()
    {
        if (directQuick || page == Page::Home)
            hide();
        else
            page = Page::Home;
    }
};

}
