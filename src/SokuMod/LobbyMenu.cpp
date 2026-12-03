//
// Created by PinkySmile on 02/10/2022.
//

#include <iostream>
#include <fstream>
#include <filesystem>
#include <encodingConverter.hpp>
#include <../directx/dinput.h>
#include "nlohmann/json.hpp"
#include "LobbyMenu.hpp"
#include "LobbyData.hpp"
#include "InLobbyMenu.hpp"
#include "Exceptions.hpp"
#include "InputBox.hpp"
#include "GuardedMutex.hpp"
#include "data.hpp"
#include "StatsMenu.hpp"
#include "AchievementsMenu.hpp"
#include "OptionsMenu.hpp"
#include "integration.hpp"
#include "createUTFTexture.hpp"
#include "ipv6map_extern.hpp"
#include "getPublicIp.hpp"
#include "PublicIpLookupState.hpp"

#define CRenderer_Unknown1 ((void (__thiscall *)(int, int))0x404AF0)
#define runOnUI(fct) this->_queueUi(fct)


extern bool activated;
#ifdef _DEBUG
extern bool debug;
#endif

enum MenuItems {
	MENUITEM_CREATE_LOBBY,
	MENUITEM_JOIN_LOBBY,
	MENUITEM_CUSTOMIZE_LOBBY,
	MENUITEM_CUSTOMIZE_AVATAR,
	MENUITEM_ACHIVEMENTS,
	MENUITEM_OPTIONS,
	MENUITEM_STATISTICS,
	MENUITEM_EXIT,
};

static std::wstring lobbyTextFromUtf8(const std::string &text)
{
	try {
		return convertEncoding<char, wchar_t, UTF8Decode, UTF16Encode>(text);
	} catch (...) {
		return std::wstring(text.begin(), text.end());
	}
}

static void setLobbyText(SokuLib::DrawUtils::Sprite &sprite, const std::wstring &text, unsigned fontSize, SokuLib::Vector2i bounds)
{
	SokuLib::Vector2i size;
	int textureId = 0;
	auto &font = lobbyData->getFont(fontSize);
	const auto originalShadow = font.description.shadow;
	const bool sharp = std::all_of(text.begin(), text.end(), [](wchar_t chr) { return chr < 0x80; });

	if (!sharp)
		font.description.shadow = 0;
	if (createTextTexture(textureId, text.c_str(), font, bounds, &size, sharp)) {
		sprite.texture.setHandle(textureId, bounds.to<unsigned>());
		sprite.setSize(size.to<unsigned>());
		sprite.rect = {0, 0, size.x, size.y};
	}
	font.description.shadow = originalShadow;
}

void displaySokuCursor(SokuLib::Vector2i pos, SokuLib::Vector2u size)
{
	SokuLib::Sprite (&CursorSprites)[3] = *(SokuLib::Sprite (*)[3])0x89A6C0;

	//0x443a50 -> Vanilla display cursor
	CursorSprites[0].scale.x = size.x * 0.00195313f;
	CursorSprites[0].scale.y = size.y / 16.f;
	pos.x -= 7;
	CursorSprites[0].render(pos.x, pos.y);
	CRenderer_Unknown1(0x896B4C, 2);
	CursorSprites[1].rotation = *(float *)0x89A450 * 4.00000000f;
	CursorSprites[1].render(pos.x, pos.y + 8.00000000f);
	CursorSprites[2].rotation = -*(float *)0x89A450 * 4.00000000f;
	CursorSprites[2].render(pos.x - 14.00000000f, pos.y - 1.00000000f);
	CRenderer_Unknown1(0x896B4C, 1);
}

LobbyMenu::Entry::Entry(const std::shared_ptr<Connection>& connection, const std::string& _ip, unsigned short _port)
	: c(connection)
	, ip(_ip)
	, port(_port)
{
	redirectIpForLocalServer = redirectIp;
}

void LobbyMenu::_refreshName() {
	SokuLib::Vector2i size;
	th123intl::ConvertCodePage(th123intl::GetTextCodePage(), (char *)SokuLib::profile1.name, CP_UTF8, this->_loadedSettings.name);
	this->_playerName.texture = {};
	this->_playerName.texture.createFromText(SokuLib::profile1.name, lobbyData->getFont(16), {200, 20}, &size);
	this->_playerName.setSize(size.to<unsigned>());
	this->_playerName.rect.width = size.x;
	this->_playerName.rect.height = size.y;
}

LobbyMenu::LobbyMenu(SokuLib::MenuConnect *parent) :
	_parent(parent)
{
	ClientConstructionGuard rollback([this]() noexcept {
		_stopWorkers();
		runClientCleanup("input assets unload", [] { inputBoxUnloadAssets(); });
	});

	if (!lobbyData)
		lobbyData = std::make_unique<LobbyData>();

	std::filesystem::path folder = profileFolderPath;

	inputBoxLoadAssets();
	this->_title.texture.loadFromFile((folder / "assets/menu/title.png").string().c_str());
	this->_title.setSize(this->_title.texture.getSize());
	this->_title.setPosition({23, 6});
	this->_title.rect.width = this->_title.getSize().x;
	this->_title.rect.height = this->_title.getSize().y;

	this->onLanguageChanged();

	this->_hidden.texture.loadFromFile((folder / "assets/avatars/hidden.png").string().c_str());
	this->_hidden.setSize(this->_hidden.texture.getSize());
	this->_hidden.rect.width = this->_hidden.getSize().x;
	this->_hidden.rect.height = this->_hidden.getSize().y;

	this->_customizeSeat.texture.loadFromFile((folder / "assets/menu/customSeat.png").string().c_str());
	this->_customizeSeat.setSize(this->_customizeSeat.texture.getSize());
	this->_customizeSeat.rect.width = this->_customizeSeat.getSize().x;
	this->_customizeSeat.rect.height = this->_customizeSeat.getSize().y;

	// Start from safe defaults, then try to load persisted settings.
	this->_loadedSettings.settings.hostPref = Lobbies::HOSTPREF_NO_PREF;
	this->_loadedSettings.player = Lobbies::PlayerCustomization{};

	std::ifstream s{folder / "settings.dat", std::ifstream::binary};

	if (s) {
		char version;
		Lobbies::LobbySettings fileSettings{};
		Lobbies::PlayerCustomization filePlayer{};

		if (s.read(&version, 1) &&
			s.read((char *)&fileSettings, sizeof(fileSettings)) &&
			s.read((char *)&filePlayer, sizeof(filePlayer))) {
			this->_loadedSettings.settings = fileSettings;
			this->_loadedSettings.player = filePlayer;
		}
	}

	if (lobbyData && !lobbyData->avatars.empty() && this->_loadedSettings.player.avatar >= lobbyData->avatars.size())
		this->_loadedSettings.player.avatar = 0;

	this->_showcases.resize(lobbyData->avatars.size());

	_refreshName();
	// For now, we get the stuff from the INI
	this->_loadedSettings.settings.hostPref = static_cast<Lobbies::HostPreference>(hostPref);
	this->_loadedSettings.pos.x = 20;

	SokuLib::Vector2i size;

	this->_version.texture.createFromText((std::string("Version ") + modVersion).c_str(), lobbyData->getFont(12), {200, 20}, &size);
	this->_version.setSize(size.to<unsigned>());
	this->_version.setPosition({635 - size.x, 460 - size.y});
	this->_version.rect.width = size.x;
	this->_version.rect.height = size.y;

	this->_customizeTexts[0].setPosition({120, 98});

	this->_customizeTexts[1].setPosition({280, 98});

	this->_customizeTexts[2].setPosition({475, 98});

	this->_loadingText.setPosition({164, 218});
	this->_loadingHint.setPosition({164, 240});
	this->onLanguageChanged();

	this->_messageBox.texture.loadFromGame("data/menu/21_Base.cv2");
	this->_messageBox.setSize(this->_messageBox.texture.getSize());
	this->_messageBox.rect.width = this->_messageBox.texture.getSize().x;
	this->_messageBox.rect.height = this->_messageBox.texture.getSize().y;
	this->_messageBox.setPosition({155, 203});

	this->_loadingGear.texture.loadFromGame("data/scene/logo/gear.bmp");
	this->_loadingGear.setSize(this->_loadingGear.texture.getSize());
	this->_loadingGear.rect.width = this->_loadingGear.texture.getSize().x;
	this->_loadingGear.rect.height = this->_loadingGear.texture.getSize().y;

	this->_lock.texture.loadFromFile((folder / "assets/menu/lock.png").string().c_str());
	this->_lock.setSize(this->_lock.texture.getSize());
	this->_lock.rect.width = this->_lock.texture.getSize().x;
	this->_lock.rect.height = this->_lock.texture.getSize().y;

	this->_unlock.texture.loadFromFile((folder / "assets/menu/unlock.png").string().c_str());
	this->_unlock.setSize(this->_unlock.texture.getSize());
	this->_unlock.rect.width = this->_unlock.texture.getSize().x;
	this->_unlock.rect.height = this->_unlock.texture.getSize().y;

	_connectionSettings = _loadedSettings;
	_hiddenLobbies = std::make_unique<HiddenLobbyStore>(folder / L"hidden-lobbies.txt");
	this->_getPublicIpThread = std::thread(&LobbyMenu::_runWorker, this, &LobbyMenu::_publicIpLoop, "public IP lookup");
	if (hasIpv6Map())
		this->_getIpv6Thread = std::thread(&LobbyMenu::_runWorker, this, &LobbyMenu::_ipv6Loop, "IPv6 lookup");
	this->_netThread = std::thread(&LobbyMenu::_runWorker, this, &LobbyMenu::_netLoop, "lobby ping");
	this->_connectThread = std::thread(&LobbyMenu::_runWorker, this, &LobbyMenu::_connectLoop, "lobby connections");
	this->_masterThread = std::thread(&LobbyMenu::_runWorker, this, &LobbyMenu::_masterServerLoop, "master server");
	rollback.dismiss();
}

LobbyMenu::~LobbyMenu()
{
	// Stop even if saving settings or formatting an error message throws.
	ClientConstructionGuard cleanup([this]() noexcept { _stopWorkers(); });
	try {
	auto path = std::filesystem::path(profileFolderPath) / "settings.dat";
	std::ofstream s{path, std::ofstream::binary};
	char version = 0;

	if (s) {
		s.write(&version, 1);
		s.write((char *)&this->_loadedSettings.settings, sizeof(this->_loadedSettings.settings));
		s.write((char *)&this->_loadedSettings.player, sizeof(this->_loadedSettings.player));
		s.close();
	} else {
		auto err = strerror(errno);
		const std::wstring str(err, err + strlen(err));
		MessageBoxW(SokuLib::window, (L"Cannot open " + path.wstring() + L" for writing: " + str).c_str(), L"Saving error", MB_ICONERROR);
	}
	} catch (...) { fprintf(stderr, "Cannot save lobby settings\n"); }
	runClientCleanup("input assets unload", [] { inputBoxUnloadAssets(); });
	_stopWorkers();
	cleanup.dismiss();
	std::lock_guard<std::mutex> connectionsMutexGuard(this->_connectionsMutex);
	this->_connections.clear();
}

void LobbyMenu::_stopWorkers()
{
	this->_open = false;
	this->_mainServer.disconnect();
	if (this->_netThread.joinable())
		this->_netThread.join();
	if (this->_masterThread.joinable())
		this->_masterThread.join();
	if (this->_connectThread.joinable())
		this->_connectThread.join();
	if (this->_getIpv6Thread.joinable())
		this->_getIpv6Thread.join();
	if (this->_getPublicIpThread.joinable())
		this->_getPublicIpThread.join();
}

void LobbyMenu::_ipv6Loop() { getIpv6Loop(_open); }

void LobbyMenu::_publicIpLoop()
{
	while (_open) {
		try {
			auto address = getMyIp(&_open);
			std::lock_guard<std::mutex> lock(_publicIpMutex);
			_publicIp = std::move(address);
			return;
		} catch (const std::exception &error) {
			if (!_open) return;
			printf("Public IP lookup deferred; lobby connections continue: %s\n", error.what());
		}
		for (unsigned i = 0; i < 300 && _open; ++i)
			std::this_thread::sleep_for(std::chrono::milliseconds(100));
	}
}

void LobbyMenu::_runWorker(void (LobbyMenu::*work)(), const char *label) noexcept
{
	runClientWorker([&] { (this->*work)(); }, [label](const char *reason) {
		fprintf(stderr, "Lobby %s worker failed: %s\n", label, reason);
	}, [this]() noexcept {
		_open = false;
		_mainServer.disconnect();
	});
}

void LobbyMenu::_netLoop()
{
	using Clock = std::chrono::steady_clock;
	auto nextAll = Clock::time_point{};
	bool wasActive = false;
	while (this->_open) {
		const auto now = Clock::now();
		const bool active = _active.load();
		const bool all = now >= nextAll || active != wasActive;
		if (all)
			nextAll = now + (active ? std::chrono::seconds(6) : std::chrono::seconds(30));
		wasActive = active;
		Lobbies::PacketPing ping;

		{
			std::lock_guard<std::mutex> lock(this->_connectionsMutex);
			const auto selected = active ? _selectedLobby.lock() : nullptr;
			for (auto &c : this->_connections) {
				if ((all || c == selected || !c->listPingSent) && c->c && c->c->hasConnected() &&
					!c->c->isInit() && c->c->isConnected()) {
					c->c->send(&ping, sizeof(ping));
					c->listPingSent = true;
				}
			}
		}
		for (int i = 0; i < 20 && this->_open && _active.load() == active; i++)
			std::this_thread::sleep_for(std::chrono::milliseconds(100));
	}
}

void LobbyMenu::_()
{
	*(int *)0x882a94 = 0x16;
}

bool (LobbyMenu::* const LobbyMenu::_updateCallbacks[])() = {
	&LobbyMenu::_normalMenuUpdate,
	&LobbyMenu::_joinLobbyUpdate,
	&LobbyMenu::_customizeAvatarUpdate
};
void (LobbyMenu::* const LobbyMenu::_renderCallbacks[])() = {
	&LobbyMenu::_dummyRender,
	&LobbyMenu::_dummyRender,
	&LobbyMenu::_customizeAvatarRender
};

void LobbyMenu::execUiCallbacks()
{
	// Background snapshots may still own a removed entry. Keep its final owner on
	// the game thread so sprite destruction cannot run on a network worker.
	_retiredEntries.erase(std::remove_if(_retiredEntries.begin(), _retiredEntries.end(),
		[](const std::shared_ptr<Entry> &entry) { return entry.use_count() == 1; }), _retiredEntries.end());
	const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(2);
	for (unsigned i = 0; i < 8 && std::chrono::steady_clock::now() < deadline; ++i) {
		std::function<void()> work;
		{
			std::lock_guard<std::mutex> lock(_queueMutex);
			if (!_workerQueue.empty()) { work = std::move(_workerQueue.front()); _workerQueue.pop_front(); }
			else if (!_refreshQueue.empty()) {
				auto first = _refreshQueue.find(_refreshOrder.front()); _refreshOrder.pop_front();
				work = std::move(first->second); _refreshQueue.erase(first);
			} else break;
		}
		work();
	}
}

void LobbyMenu::_queueUi(std::function<void()> work, const void *refreshKey)
{
	std::lock_guard<std::mutex> lock(_queueMutex);
	if (refreshKey) {
		if (_refreshQueue.count(refreshKey)) _refreshQueue[refreshKey] = std::move(work);
		else if (_refreshQueue.size() < 1024) { _refreshOrder.push_back(refreshKey); _refreshQueue.emplace(refreshKey, std::move(work)); }
	} else if (_workerQueue.size() < 1024) _workerQueue.emplace_back(std::move(work));
}

int LobbyMenu::onProcess()
{
	if (!_open) return false;
	try {
		{ std::lock_guard<std::mutex> lock(_settingsMutex); _connectionSettings = _loadedSettings; }
		execUiCallbacks();
		if (!_open) return false;
		inputBoxUpdate();
		if (inputBoxShown)
			return true;
		if (SokuLib::checkKeyOneshot(DIK_ESCAPE, 0, 0, 0)) {
			playSound(0x29);
			this->_open = false;
			return false;
		}
		if (this->_mainServer.isDisconnected()) {
			this->_loadingGear.setRotation(this->_loadingGear.getRotation() + 0.1);
			return true;
		}
		return (this->*_updateCallbacks[this->_menuState])();
	} catch (std::exception &e) {
		MessageBoxA(
			SokuLib::window,
			(
				"Error updating lobby menu.\n"
				"Please, report this error.\n"
				"\n"
				"Error:\n" +
				std::string(e.what())
			).c_str(),
			"SokuLobby error",
			MB_ICONERROR
		);
		return false;
	}
}

bool LobbyMenu::_normalMenuUpdate()
{
	if (SokuLib::inputMgrs.input.b == 1) {
		playSound(0x29);
		this->_open = false;
		return false;
	}
	if (std::abs(SokuLib::inputMgrs.input.verticalAxis) == 1 || (std::abs(SokuLib::inputMgrs.input.verticalAxis) > 36 && std::abs(SokuLib::inputMgrs.input.verticalAxis) % 6 == 0)) {
		if (SokuLib::inputMgrs.input.verticalAxis < 0) {
			this->_menuCursor += 8;
			this->_menuCursor--;
		} else
			this->_menuCursor++;
		this->_menuCursor %= 8;
		playSound(0x27);
	}
	if (SokuLib::inputMgrs.input.spellcard == 1) {
		setWideInputBoxCallbacks([this](const std::wstring &wideValue) {
			GuardedMutex m{this->_connectionsMutex};
			try {
				auto value = convertEncoding<wchar_t, char, UTF16Decode, UTF8Encode>(wideValue);
				auto colon = value.find_last_of(':');
				auto ip = value.substr(0, colon);
				unsigned short port = colon == std::string::npos ? 10800 : std::stoul(value.substr(colon + 1));
				m.lock();
				this->_connections.emplace_back(new Entry{std::shared_ptr<Connection>(), ip, port});
				playSound(0x28);
			} catch (std::exception &e) {
				puts(e.what());
				playSound(0x29);
			}
		});
		openWideInputDialog(chineseLanguage ? L"\u8F93\u5165\u5927\u5385 IP" : L"Enter lobby IP", L"localhost:10800", 255);
	}
	if (SokuLib::inputMgrs.input.a == 1) {
		playSound(0x28);
		switch (this->_menuCursor) {
		case MENUITEM_JOIN_LOBBY:
			this->_menuState = 1;
			break;
		case MENUITEM_CUSTOMIZE_AVATAR:
			this->_customCursor = 0;
			this->_avatarTop = 0;
			this->_refreshAvatarCustomText();
			this->_showcases.clear();
			this->_showcases.resize(lobbyData->avatars.size());
			this->_customizeTexts[0].tint = SokuLib::Color::White;
			this->_customizeTexts[1].tint = SokuLib::Color{0x80, 0x80, 0x80, 0xFF};
			this->_customizeTexts[2].tint = SokuLib::Color{0x80, 0x80, 0x80, 0xFF};
			this->_menuState = 2;
			break;
		case MENUITEM_CREATE_LOBBY:
			MessageBoxW(
				SokuLib::window,
				chineseLanguage ? L"\u6682\u4E0D\u652F\u6301\u5728\u6E38\u620F\u5185\u521B\u5EFA\u5927\u5385\u3002\n\u8BF7\u4F7F\u7528\u6A21\u7EC4\u63D0\u4F9B\u7684 RunServer.bat \u521B\u5EFA\u5927\u5385\u3002" : L"Creating lobbies in game is not yet supported.\nUse the RunServer.bat helper provided with the mod to create a lobby.",
				chineseLanguage ? L"\u90E8\u5206\u529F\u80FD\u5C1A\u672A\u5B9E\u73B0" : L"Partially implemented",
				MB_ICONINFORMATION
			);
			break;
		case MENUITEM_CUSTOMIZE_LOBBY:
			MessageBoxW(SokuLib::window, chineseLanguage ? L"\u8BE5\u529F\u80FD\u5C1A\u672A\u5B9E\u73B0\u3002" : L"Not implemented", chineseLanguage ? L"\u5C1A\u672A\u5B9E\u73B0" : L"Not implemented", MB_ICONINFORMATION);
			break;
		case MENUITEM_OPTIONS:
			SokuLib::activateMenu(new OptionsMenu(this));
			break;
		case MENUITEM_ACHIVEMENTS:
			SokuLib::activateMenu(new AchievementsMenu());
			break;
		case MENUITEM_STATISTICS:
			SokuLib::activateMenu(new StatsMenu());
			break;
		case MENUITEM_EXIT:
			activated = false;
			break;
		}
	}
	return true;
}

bool LobbyMenu::_joinLobbyUpdate()
{
	if (SokuLib::inputMgrs.input.b == 1) {
		playSound(0x29);
		this->_menuState = 0;
		return true;
	}
	std::unique_lock<std::mutex> connectionsLock(this->_connectionsMutex);
	std::vector<std::shared_ptr<Entry>> visible;
	for (const auto &entry : _connections) if (!entry->hidden) visible.push_back(entry);
	const auto previous = _selectedLobby.lock();
	const auto selected = std::find(visible.begin(), visible.end(), previous);
	const bool selectionRemoved = previous && selected == visible.end();
	_lobbyCtr = selected != visible.end() ? static_cast<int>(selected-visible.begin()) : 0;
	if (std::abs(SokuLib::inputMgrs.input.verticalAxis) == 1 || (std::abs(SokuLib::inputMgrs.input.verticalAxis) > 36 && std::abs(SokuLib::inputMgrs.input.verticalAxis) % 6 == 0)) {
		if (SokuLib::inputMgrs.input.verticalAxis < 0) {
			this->_lobbyCtr += visible.size();
			this->_lobbyCtr--;
		} else
			this->_lobbyCtr++;
		if (!visible.empty())
			this->_lobbyCtr %= visible.size();
		playSound(0x27);
	}
	if (!visible.empty()) _selectedLobby = visible[_lobbyCtr]; else _selectedLobby.reset();
	if (SokuLib::inputMgrs.input.a == 1 && !selectionRemoved) {
		if (this->_lobbyCtr < visible.size() && visible[this->_lobbyCtr]->c && visible[this->_lobbyCtr]->c->isConnected()) {
			auto c = visible[this->_lobbyCtr];
			auto selected = c->c;
			connectionsLock.unlock(); // Do not construct a menu while holding the list lock.

			if (c->passwd) {
				setWideInputBoxCallbacks([this, selected](const std::wstring &value){
					if (selected && selected->isConnected()) {
						selected->setPassword(convertEncoding<wchar_t, char, UTF16Decode, UTF8Encode>(value));
						selected->setInitialPlayer(_loadedSettings);
						SokuLib::activateMenu(new InLobbyMenu(this, this->_parent, selected));
						this->_active = false;
						playSound(0x28);
					} else
						playSound(0x29);
				});
				openWideInputDialog(chineseLanguage ? L"\u8F93\u5165\u5927\u5385\u5BC6\u7801" : L"Enter password", L"", 255, L'*');
			} else {
				selected->setInitialPlayer(_loadedSettings);
				SokuLib::activateMenu(new InLobbyMenu(this, this->_parent, selected));
				this->_active = false;
				playSound(0x28);
			}
		} else
			playSound(0x29);
	}
	return true;
}

void LobbyMenu::_updateTopAvatarOffset()
{
	SokuLib::Vector2i pos{78, static_cast<int>(130 - this->_avatarTop)};
	int size = 0;

	for (int i = 0; i < lobbyData->avatars.size(); i++) {
		auto &avatar = lobbyData->avatars[i];
		auto &showcase = this->_showcases[i];
		constexpr unsigned maxBottom = 362;

		if (pos.x + avatar.sprite.rect.width > 347) {
			pos.x = 78;
			pos.y += size;
			size = 0;
		}

		if (i == this->_customCursor) {
			if (pos.y < 130) {
				this->_avatarTop -= 130 - pos.y;
				return;
			}

			auto bottom = pos.y + (avatar.sprite.texture.getSize().y / 2) * avatar.scale / 2;

			if (bottom > maxBottom)
				this->_avatarTop += (bottom - maxBottom) * 2 / avatar.scale;
			return;
		}
		pos.x += avatar.sprite.rect.width;
		size = max(size, avatar.sprite.texture.getSize().y / 2);
	}
}

bool LobbyMenu::_customizeAvatarUpdate()
{
	if (SokuLib::inputMgrs.input.a == 1 && this->_customCursor >= 0) {
		if (!lobbyData->isLocked(lobbyData->avatars[this->_customCursor])) {
			playSound(0x28);
			this->_loadedSettings.player.avatar = this->_customCursor;
		} else
			playSound(0x29);
		return true;
	}
	if (SokuLib::inputMgrs.input.b == 1) {
		playSound(0x29);
		this->_menuState = 0;
		return true;
	}
	if (std::abs(SokuLib::inputMgrs.input.horizontalAxis) == 1 || (std::abs(SokuLib::inputMgrs.input.horizontalAxis) > 36 && std::abs(SokuLib::inputMgrs.input.horizontalAxis) % 6 == 0)) {
		playSound(0x27);
		if (this->_customCursor == 0 && SokuLib::inputMgrs.input.horizontalAxis < 0)
			this->_customCursor += lobbyData->avatars.size() - 1;
		else
			this->_customCursor = (this->_customCursor + (int)std::copysign(1, SokuLib::inputMgrs.input.horizontalAxis)) % lobbyData->avatars.size();
		this->_updateTopAvatarOffset();
		this->_refreshAvatarCustomText();
	}
	if (std::abs(SokuLib::inputMgrs.input.verticalAxis) == 1 || (std::abs(SokuLib::inputMgrs.input.verticalAxis) > 36 && std::abs(SokuLib::inputMgrs.input.verticalAxis) % 6 == 0)) {
		playSound(0x27);
		constexpr int avatarsPerRow = 4;
		if (SokuLib::inputMgrs.input.verticalAxis < 0) {
			if (this->_customCursor < avatarsPerRow) {
				auto column = this->_customCursor % avatarsPerRow;
				auto last = static_cast<int>(lobbyData->avatars.size()) - 1;

				this->_customCursor = last - (last - column + avatarsPerRow) % avatarsPerRow;
			} else
				this->_customCursor -= avatarsPerRow;
		} else if (this->_customCursor + avatarsPerRow >= lobbyData->avatars.size())
			this->_customCursor %= avatarsPerRow;
		else
			this->_customCursor += avatarsPerRow;
		this->_updateTopAvatarOffset();
		this->_refreshAvatarCustomText();
	}
	for (int i = 0; i < lobbyData->avatars.size(); i++) {
		auto &avatar = lobbyData->avatars[i];
		auto &showcase = this->_showcases[i];

		showcase.animCtr++;
		if (showcase.animCtr < avatar.animationsStep)
			continue;
		showcase.animCtr = 0;
		showcase.anim++;
		if (showcase.anim < avatar.nbAnimations)
			continue;
		showcase.anim = 0;
		showcase.action++;
		if (showcase.action < 8)
			continue;
		showcase.action = 0;
		showcase.side = !showcase.side;
	}
	return true;
}

int LobbyMenu::onRender()
{
	try {
		this->_title.draw();
		if (this->_mainServer.isDisconnected()) {
			this->_messageBox.draw();
			this->_loadingText.draw();
			this->_loadingHint.draw();
			if (this->_lastError.empty()) {
				this->_loadingGear.setRotation(-this->_loadingGear.getRotation());
				this->_loadingGear.setPosition({412, 227});
				this->_loadingGear.draw();
				this->_loadingGear.setRotation(-this->_loadingGear.getRotation());
				this->_loadingGear.setPosition({412 + 23, 227 - 18});
				this->_loadingGear.draw();
			}
			return 0;
		}
		if (this->_menuCursor == 7)
			displaySokuCursor({50, 366}, {180, 16});
		else
			displaySokuCursor({50, static_cast<int>(126 + this->_menuCursor * 24)}, {180, 16});
		this->_ui.draw();
		{
		std::lock_guard<std::mutex> lock(this->_connectionsMutex);
		int row = 0;
		for (int i = 0; i < this->_connections.size(); i++) {
			auto &connection = *this->_connections[i];
			if (connection.hidden) continue;
			if (_menuState == 1 && _selectedLobby.lock() == _connections[i])
				displaySokuCursor({312, 120 + row * 16}, {220, 16});

			connection.name.setPosition({312, 120 + row * 16});
			connection.name.draw();
			connection.playerCount.setPosition({static_cast<int>(619 - connection.playerCount.getSize().x), 120 + row * 16});
			connection.playerCount.draw();
			if (!connection.first) {
				(connection.passwd ? this->_lock : this->_unlock).setPosition({292, 120 + row * 16});
				(connection.passwd ? this->_lock : this->_unlock).draw();
			}
			++row;
		}
		}
		(this->*_renderCallbacks[this->_menuState])();
		inputBoxRender();
		this->_version.draw();
	} catch (std::exception &e) {
		MessageBoxA(
			SokuLib::window,
			(
				"Error updating lobby menu.\n"
				"Please, report this error.\n"
				"\n"
				"Error:\n" +
				std::string(e.what())
			).c_str(),
			"SokuLobby error",
			MB_ICONERROR
		);
	}
	return 0;
}

void LobbyMenu::_dummyRender()
{
}

void LobbyMenu::_customizeAvatarRender()
{
	this->_customizeSeat.draw();
	for (auto &sprite : this->_customizeTexts)
		sprite.draw();

	SokuLib::Vector2i pos{78, static_cast<int>(130 - this->_avatarTop)};
	int size = 0;
#ifdef _DEBUG
	SokuLib::DrawUtils::RectangleShape rect;

	if (debug) {
		rect.setBorderColor(SokuLib::Color::White);
		rect.setFillColor(SokuLib::Color{0xFF, 0xFF, 0xFF, 0xA0});
	}
#endif
	for (int i = 0; i < lobbyData->avatars.size(); i++) {
		auto &avatar = lobbyData->avatars[i];
		auto &showcase = this->_showcases[i];
		constexpr int maxBottom = 362;

		if (pos.x + avatar.sprite.rect.width > 347) {
			pos.x = 78;
			pos.y += size;
			size = 0;
			if (pos.y >= maxBottom)
				break;
		}

		auto locked = lobbyData->isLocked(avatar);
		auto otherSprite = locked && avatar.hidden;

		if (otherSprite) {
			auto bottom = pos.y + this->_hidden.texture.getSize().y;

			this->_hidden.rect.width = this->_hidden.texture.getSize().x;
			if (bottom > maxBottom)
				this->_hidden.rect.height = this->_hidden.texture.getSize().y - (bottom - maxBottom);
			else
				this->_hidden.rect.height = this->_hidden.texture.getSize().y;
			this->_hidden.setSize({
				static_cast<unsigned int>(this->_hidden.rect.width),
				static_cast<unsigned int>(this->_hidden.rect.height)
			});
			this->_hidden.rect.left = 0;
			this->_hidden.rect.top = 0;

			auto realPos = pos;

			if (pos.y + (int)this->_hidden.texture.getSize().y <= 130);
			else if (pos.y < 130) {
				this->_hidden.rect.top += 130 - pos.y;
				this->_hidden.rect.height -= 130 - pos.y;
				pos.y = 130;
				this->_hidden.setSize({
					static_cast<unsigned int>(this->_hidden.rect.width),
					static_cast<unsigned int>(this->_hidden.rect.height)
				});
			}
			this->_hidden.setPosition(pos);
#ifdef _DEBUG
			if (debug) {
				rect.setSize(this->_hidden.getSize());
				rect.setPosition(pos);
				if (this->_hidden.getPosition().y >= 130)
					rect.draw();
			}
#endif

			if (this->_customCursor == i)
				displaySokuCursor(pos + SokuLib::Vector2i{8, 0}, this->_hidden.getSize());
			pos = realPos;
			size = max(size, this->_hidden.texture.getSize().y);
			if (this->_hidden.getPosition().y >= 130) {
				this->_hidden.draw();
				if (locked && bottom <= maxBottom) {
					this->_lock.setPosition(
						pos + SokuLib::Vector2i{
							static_cast<int>(this->_hidden.rect.width / 2 - this->_lock.getSize().x / 2),
							static_cast<int>(this->_hidden.texture.getSize().y / 2)
						}
					);
					if (this->_lock.getPosition().y >= 130)
						this->_lock.draw();
				}
			}
			pos.x += this->_hidden.getSize().x;
		} else {
			auto bottom = pos.y + (avatar.sprite.texture.getSize().y / 2) * avatar.scale / 2;

			if (bottom > maxBottom)
				avatar.sprite.rect.height = avatar.sprite.texture.getSize().y / 2 - (bottom - maxBottom) * 2 / avatar.scale;
			else
				avatar.sprite.rect.height = avatar.sprite.texture.getSize().y / 2;
			avatar.sprite.setSize({
				static_cast<unsigned int>(avatar.sprite.rect.width * avatar.scale / 2),
				static_cast<unsigned int>(avatar.sprite.rect.height * avatar.scale / 2)
			});
			avatar.sprite.rect.left = avatar.sprite.rect.width * showcase.anim;
			avatar.sprite.rect.top = (avatar.sprite.texture.getSize().y / 2) * (showcase.action / 4);

			auto realPos = pos;

			if (pos.y + (int)avatar.sprite.getSize().y <= 130);
			else if (pos.y < 130) {
				avatar.sprite.rect.top += 130 - pos.y;
				avatar.sprite.rect.height -= (130 - pos.y) * 2 / avatar.scale;
				pos.y = 130;
				avatar.sprite.setSize({
					static_cast<unsigned int>(avatar.sprite.rect.width * avatar.scale / 2),
					static_cast<unsigned int>(avatar.sprite.rect.height * avatar.scale / 2)
				});
			}
			avatar.sprite.setPosition(pos);
#ifdef _DEBUG
			if (debug) {
				rect.setSize(avatar.sprite.getSize());
				rect.setPosition(pos);
				if (avatar.sprite.getPosition().y >= 130)
					rect.draw();
			}
#endif

			if (this->_customCursor == i)
				displaySokuCursor(pos + SokuLib::Vector2i{8, 0}, avatar.sprite.getSize());
			pos = realPos;
			size = max(size, (avatar.sprite.texture.getSize().y / 2) * avatar.scale / 2);
			avatar.sprite.setMirroring(showcase.side, false);
			avatar.sprite.tint = locked ? SokuLib::Color{0x60, 0x60, 0x60, 0xFF} : SokuLib::Color::White;
			if (avatar.sprite.getPosition().y >= 130) {
				avatar.sprite.draw();
				if (locked && bottom <= maxBottom) {
					this->_lock.setPosition(
						pos + SokuLib::Vector2i{
							static_cast<int>(avatar.sprite.rect.width * avatar.scale / 2 / 2 - this->_lock.getSize().x / 2),
							static_cast<int>(avatar.sprite.texture.getSize().y / 2 * avatar.scale / 2 / 2)
						}
					);
					if (this->_lock.getPosition().y >= 130)
						this->_lock.draw();
				}
			}
			pos.x += avatar.sprite.getSize().x;
			avatar.sprite.rect.height = avatar.sprite.texture.getSize().y / 2;
			avatar.sprite.setSize({
				static_cast<unsigned int>(avatar.sprite.rect.width * avatar.scale),
				static_cast<unsigned int>(avatar.sprite.rect.height * avatar.scale)
			});
		}
	}
	this->_renderAvatarCustomText();
	this->_renderCustomAvatarPreview();
}

void LobbyMenu::setActive()
{
	this->_active = true;
}

void LobbyMenu::onHostPrefChanged()
{
	this->_loadedSettings.settings.hostPref = static_cast<Lobbies::HostPreference>(hostPref);
}

void LobbyMenu::onLanguageChanged()
{
	auto folder = std::filesystem::path(profileFolderPath);
	auto lobbyList = folder / (chineseLanguage ? "assets/menu/lobbylist-cn.png" : "assets/menu/lobbylist.png");
	if (!this->_ui.texture.loadFromFile(lobbyList.string().c_str()) && chineseLanguage)
		this->_ui.texture.loadFromFile((folder / "assets/menu/lobbylist.png").string().c_str());
	this->_ui.setSize(this->_ui.texture.getSize());
	this->_ui.rect.width = this->_ui.getSize().x;
	this->_ui.rect.height = this->_ui.getSize().y;
	setLobbyText(this->_customizeTexts[0], chineseLanguage ? L"\u5934\u50CF" : L"Avatar", 20, {600, 74});
	setLobbyText(this->_customizeTexts[1], chineseLanguage ? L"\u9970\u54C1" : L"Accessory", 20, {600, 74});
	setLobbyText(this->_customizeTexts[2], chineseLanguage ? L"\u79F0\u53F7" : L"Title", 20, {600, 74});
	setLobbyText(this->_loadingText, chineseLanguage ? L"\u6B63\u5728\u8FDE\u63A5\u4E3B\u670D\u52A1\u5668..." : L"Connecting to server...", 16, {600, 74});
	setLobbyText(this->_loadingHint, chineseLanguage ? L"\u6309 S \u5207\u6362\u5230\u666E\u901A\u6A21\u5F0F" : L"Press S to switch to normal mode", 14, {600, 32});
}

void LobbyMenu::_masterServerLoop()
{
	while (this->_open) {

		if (this->_mainServer.isDisconnected())
			try {
					auto fct = [this]{
						setLobbyText(
							this->_loadingText,
							chineseLanguage ? L"\u6B63\u5728\u8FDE\u63A5\u4E3B\u670D\u52A1\u5668..." : L"Connecting to server...",
							16,
							{600, 74}
						);
						setLobbyText(this->_loadingHint, chineseLanguage ? L"\u6309 S \u5207\u6362\u5230\u666E\u901A\u6A21\u5F0F" : L"Press S to switch to normal mode", 14, {600, 32});
				};
				runOnUI(([this, fct] { _lastError.clear(); fct(); }));
				this->_mainServer.connect(servHost, servPort);
				puts("Connected!");
			} catch (std::exception &e) {
				auto error = lobbyTextFromUtf8(e.what());
				auto fct = [this, error]{
					setLobbyText(
						this->_loadingText,
						(chineseLanguage ? L"\u8FDE\u63A5\u5931\u8D25\uFF0C\u5DF2\u5207\u6362\u5230\u666E\u901A\u6A21\u5F0F\uFF1A" : L"Connection failed; switched to normal mode: ") + error,
						16,
						{600, 74}
					);
					this->_loadingHint.texture.destroy();
					this->_loadingHint.setSize({0, 0});
				};
				runOnUI(([this, fct, reason = std::string(e.what())] {
					_lastError = reason;
					// The native connection menu still owns this LobbyMenu.
					// Closing it here returns false to the title scene.
					activated = false;
					playSound(0x28);
					fct();
				}));
				
				goto fail;
				
			}

		try {
			char packet[6] = {0};
			std::vector<std::pair<unsigned short, std::string>> elems;
			auto readEntry = [&] {
				for (size_t received = 0; received < sizeof(packet);) {
					const auto bytes = _mainServer.read(packet + received, static_cast<int>(sizeof(packet) - received));
					if (!bytes) throw EOFException("Connection closed");
					received += bytes;
				}
			};

			packet[0] = 1;
			this->_mainServer.send(std::string(packet, 3));
			readEntry();
			while (packet[0] || packet[1]) {
				struct in_addr addr;

				addr.S_un.S_un_b.s_b1 = packet[2];
				addr.S_un.S_un_b.s_b2 = packet[3];
				addr.S_un.S_un_b.s_b3 = packet[4];
				addr.S_un.S_un_b.s_b4 = packet[5];
				elems.emplace_back(static_cast<unsigned char>(packet[0]) | (static_cast<unsigned short>(static_cast<unsigned char>(packet[1])) << 8), inet_ntoa(addr));
				readEntry();
			}
			auto applyList = [this, elems = std::move(elems)] {
				std::lock_guard<std::mutex> lock(_connectionsMutex);
				this->_connections.erase(std::remove_if(this->_connections.begin(), this->_connections.end(), [&elems, this](const std::shared_ptr<Entry> &e){
				const bool remove = (!e->c || !e->c->isConnected()) && std::find_if(elems.begin(), elems.end(), [&e](const std::pair<unsigned short, std::string> &e1){
					return e->port == e1.first && e->ip == e1.second;
				}) == elems.end();
				if (remove) _retiredEntries.push_back(e);
				return remove;
				}), this->_connections.end());
				for (const auto &elem : elems) {
				if (std::find_if(this->_connections.begin(), this->_connections.end(), [&elem](const std::shared_ptr<Entry> &e){
					return e->ip == elem.second && e->port == elem.first;
				}) == this->_connections.end()) {
					this->_connections.emplace_back(new Entry{std::shared_ptr<Connection>(), elem.second, elem.first});
					const auto restoredHidden = _hiddenLobbies->contains(elem.second + ":" + std::to_string(elem.first));
					this->_connections.back()->hidden = restoredHidden;
					this->_connections.back()->probe.hidden = restoredHidden;

					auto c = this->_connections.back();

					auto fct = [c]{
						setLobbyText(c->name, chineseLanguage ? L"\u5927\u5385\u8FDE\u63A5\u6B63\u5728\u6392\u961F..." : L"Connection to the lobby in queue...", 16, {300, 74});
						c->name.tint = SokuLib::Color{0xA0, 0xA0, 0xA0, 0xFF};
					};
					runOnUI(fct);
				}
				}
			};
			_queueUi(std::move(applyList), this);
		} catch (std::exception &e) {
			this->_mainServer.disconnect();
			auto error = lobbyTextFromUtf8(e.what());
			auto fct = [this, error]{
				setLobbyText(
					this->_loadingText,
					(chineseLanguage ? L"\u4E0E\u4E3B\u670D\u52A1\u5668\u901A\u4FE1\u65F6\u51FA\u9519\uFF1A" : L"Error communicating with master server: ") + error,
					16,
					{600, 74}
				);
				this->_loadingHint.texture.destroy();
				this->_loadingHint.setSize({0, 0});
			};
			runOnUI(([this, fct, reason = std::string(e.what())] {
				_lastError = reason;
				activated = false;
				fct();
			}));
		}
	fail:
		for (int i = 0; i < 100 && this->_open; i++)
			std::this_thread::sleep_for(std::chrono::milliseconds(100));
	}
}

void LobbyMenu::_connectLoop()
{
	while (this->_open) {
		for (int j = 0; this->_open; j++) {
			std::shared_ptr<Entry> connection;
			std::shared_ptr<Connection> transport;
			{
				std::lock_guard<std::mutex> lock(this->_connectionsMutex);
				if (j >= this->_connections.size()) break;
				connection = this->_connections[j];
				transport = connection->c;
			}

			auto weak = std::weak_ptr(connection);

			try {
				std::string publicIp;
				{ std::lock_guard<std::mutex> lock(_publicIpMutex); publicIp = _publicIp; }
				const auto ip = preferredLobbyAddress(connection->ip, publicIp, connection->redirectIpForLocalServer);
				const bool routeChanged = !connection->connectIp.empty() && connection->connectIp != ip;
				const auto now = LobbyProbe::Clock::now();
				const auto key = connection->ip + ":" + std::to_string(connection->port);
				auto &probe = connection->probe;
				if (routeChanged) probe.pending = false;
				if (probe.pending) {
					const auto info = transport ? transport->getLobbyInfo() : Connection::LobbyInfo{};
					const bool responsive = transport && transport->hasConnected() && transport->isConnected() &&
						(!info.name.empty() || info.maxPlayers != 0);
					if (responsive) {
						if (probe.finish(true, now)) _hiddenLobbies->update(key, false);
					} else if (!transport || !transport->isConnected() || probe.expired(now)) {
						if (transport && transport->isConnected()) transport->error("Lobby information request timed out");
						if (probe.finish(false, now)) _hiddenLobbies->update(key, true);
						connection->hidden = probe.hidden;
					}
				}
				if (routeChanged || !transport || !transport->isConnected()) {
					if (!routeChanged && !probe.due(now))
						continue;
					connection->first = false;

					auto fct = [connection]{
						if (connection->hidden) return;
						setLobbyText(connection->name, chineseLanguage ? L"\u6B63\u5728\u8FDE\u63A5\u5927\u5385..." : L"Connecting to lobby...", 16, {300, 74});
						connection->name.tint = SokuLib::Color{0xFF, 0xFF, 0x00, 0xFF};
					};
					runOnUI(fct);

					if (!this->_open)
						break;
					Player settings;
					{ std::lock_guard<std::mutex> lock(_settingsMutex); settings = _connectionSettings; }
					transport = std::make_shared<Connection>(ip, connection->port, settings);
					connection->connectIp = ip;
					std::shared_ptr<Connection> retired;
					{
						std::lock_guard<std::mutex> lock(_connectionsMutex);
						retired.swap(connection->c);
						connection->c = transport;
						connection->listPingSent = false;
					}

					std::lock_guard<std::mutex> functionMutexGuard(transport->functionMutex);
					transport->onError = [weak, this](const std::string &msg) {
						auto fct = [weak, msg, this]{
							auto c = weak.lock();

							std::cerr << "Error:" << msg << std::endl;
							if (!c)
								return;
							if (c->hidden) return;
							c->lastName = msg;
							c->name.texture.createFromText(c->lastName.c_str(), lobbyData->getFont(16), {300, 74});
							c->name.setSize({
								c->name.texture.getSize().x,
								c->name.texture.getSize().y
							});
							c->name.rect.width = c->name.texture.getSize().x;
							c->name.rect.height = c->name.texture.getSize().y;
							c->name.tint = SokuLib::Color::Red;

						};
						runOnUI(fct);
					};
					transport->onImpMsg = [weak, this](const std::string &msg) {
						auto fct = [weak, msg, this]{
							auto c = weak.lock();

							std::cerr << "Broadcast: " << msg << std::endl;
							if (!c)
								return;
							if (c->hidden) return;
							c->lastName = msg;
							c->name.texture.createFromText(c->lastName.c_str(), lobbyData->getFont(16), {300, 74});
							c->name.setSize({
								c->name.texture.getSize().x,
								c->name.texture.getSize().y
							});
							c->name.rect.width = c->name.texture.getSize().x;
							c->name.rect.height = c->name.texture.getSize().y;
							c->name.tint = SokuLib::Color{0xFF, 0x80, 0x00};
							if (this->_active)
								playSound(23);
						};
						runOnUI(fct);
					};
					probe.begin(now);
					transport->startThread();
				}

				auto info = transport->getLobbyInfo();
				const bool responsive = transport->hasConnected() && transport->isConnected() &&
					(!info.name.empty() || info.maxPlayers != 0);
				auto fct = [info, connection, transport, responsive, this]{
					{ std::lock_guard<std::mutex> lock(_connectionsMutex); if (connection->c != transport) return; }
					if (!transport->isConnected()) return;
					if (responsive) connection->hidden = false;
					else if (connection->hidden) return;
					connection->passwd = info.hasPwd;
					if (connection->lastName != info.name) {
						SokuLib::Vector2i size;
						int texId = 0;

						if (!createTextTexture(texId, convertEncoding<char, wchar_t, UTF8Decode, UTF16Encode>(info.name).c_str(), lobbyData->getFont(16), {300, 74}, &size)) {
							puts("Error creating text texture");
							return; // Retain the old texture and retry on the next refresh.
						}
						connection->lastName = info.name;
						connection->name.texture.setHandle(texId, {300, 74});
						connection->name.setSize({
							connection->name.texture.getSize().x,
							connection->name.texture.getSize().y
						});
						connection->name.rect.width = connection->name.texture.getSize().x;
						connection->name.rect.height = connection->name.texture.getSize().y;
						connection->name.tint = SokuLib::Color::White;
					}
					if (
						connection->lastPlayerCount.first != info.currentPlayers ||
						connection->lastPlayerCount.second != info.maxPlayers
					) {
						SokuLib::Vector2i size;

						connection->lastPlayerCount = {info.currentPlayers, info.maxPlayers};
						connection->playerCount.texture.createFromText((std::to_string(info.currentPlayers) + "/" + std::to_string(info.maxPlayers)).c_str(), lobbyData->getFont(16), {300, 74}, &size);
						connection->playerCount.setSize(size.to<unsigned>());
						connection->playerCount.rect.width = connection->playerCount.getSize().x;
						connection->playerCount.rect.height = connection->playerCount.getSize().y;
						connection->playerCount.tint = SokuLib::Color::White;
					}
				};
				_queueUi(std::move(fct), connection.get());
			} catch (std::exception &e) {
				if (!this->_open)
					break;
				auto ptr = std::string(e.what());
				auto fct = [ptr, connection]{
					if (connection->hidden) return;
					connection->lastName.clear();
					connection->lastPlayerCount = {0, 0};
					connection->name.texture.createFromText(ptr.c_str(), lobbyData->getFont(16), {300, 74});
					connection->name.setSize({
						connection->name.texture.getSize().x,
						connection->name.texture.getSize().y
					});
					connection->name.rect.width = connection->name.texture.getSize().x;
					connection->name.rect.height = connection->name.texture.getSize().y;
					connection->name.tint = SokuLib::Color::Red;
					connection->playerCount.texture.destroy();
					connection->playerCount.setSize({0, 0});
				};

				runOnUI(fct);
			}
		}
		if (!this->_open)
			break;
		std::this_thread::sleep_for(std::chrono::milliseconds(100));
	}
}

void LobbyMenu::_refreshAvatarCustomText()
{
	auto &avatar = lobbyData->avatars[this->_customCursor];

	if (lobbyData->isLocked(avatar) && avatar.hidden)
		this->_customAvatarName.texture.createFromText("????????", lobbyData->getFont(16), {600, 74});
	else
		this->_customAvatarName.texture.createFromText(avatar.name.c_str(), lobbyData->getFont(16), {600, 74});
	this->_customAvatarName.setSize(this->_customAvatarName.texture.getSize());
	this->_customAvatarName.rect.width = this->_loadingText.texture.getSize().x;
	this->_customAvatarName.rect.height = this->_loadingText.texture.getSize().y;
	this->_customAvatarName.setPosition({354 + avatar.sprite.rect.width, 312});
	this->_customAvatarName.tint = lobbyData->isLocked(avatar) ? SokuLib::Color::Red : SokuLib::Color::Green;

	this->_customAvatarRequ.setPosition({354 + avatar.sprite.rect.width, 330});
	if (!avatar.requirement) {
		if (chineseLanguage)
			setLobbyText(this->_customAvatarRequ, L"\u9ED8\u8BA4\u89E3\u9501", 12, {600, 74});
		else
			this->_customAvatarRequ.texture.createFromText("Unlocked by default", lobbyData->getFont(12), {600, 74});
	} else if (chineseLanguage) {
		setLobbyText(this->_customAvatarRequ, L"\u89E3\u9501\u6761\u4EF6\uFF1A" + lobbyTextFromUtf8(avatar.requirement->name), 12, {600, 74});
	}
	else if (avatar.requirement->name.size() <= 22)
		this->_customAvatarRequ.texture.createFromText(("Unlocked by completing<br>\"<color 8080FF>" + avatar.requirement->name + "</color>\"").c_str(), lobbyData->getFont(12), {600, 74});
	else {
		auto name = avatar.requirement->name;
		int pos = 23;
		constexpr int offset = 6;

		while (pos && !isspace(name[pos]))
			pos--;
		name = name.substr(0, pos) + "<br>" + name.substr(pos + 1);
		this->_customAvatarRequ.texture.createFromText(("Unlocked by completing<br>\"<color 8080FF>" + name + "</color>\"").c_str(), lobbyData->getFont(12), {600, 74});
		this->_customAvatarName.setPosition({354 + avatar.sprite.rect.width, 312 - offset});
		this->_customAvatarRequ.setPosition({354 + avatar.sprite.rect.width, 330 - offset});
	}
	this->_customAvatarRequ.setSize(this->_customAvatarRequ.texture.getSize());
	this->_customAvatarRequ.rect.width = this->_customAvatarRequ.texture.getSize().x;
	this->_customAvatarRequ.rect.height = this->_customAvatarRequ.texture.getSize().y;
}

void LobbyMenu::_renderAvatarCustomText()
{
	auto &avatar = lobbyData->avatars[this->_customCursor];
	auto locked = lobbyData->isLocked(avatar);
	auto otherSprite = locked && avatar.hidden;
	auto &sprite = otherSprite ? this->_hidden : avatar.sprite;

	if (!otherSprite)
		avatar.sprite.setSize({
			static_cast<unsigned int>(avatar.sprite.rect.width * avatar.scale / 2),
			static_cast<unsigned int>(avatar.sprite.rect.height * avatar.scale / 2)
		});
	sprite.setPosition({
		static_cast<int>(384 - sprite.getSize().x / 2),
		static_cast<int>(360 - sprite.getSize().y)
	});
#ifdef _DEBUG
	if (debug) {
		SokuLib::DrawUtils::RectangleShape rect;

		rect.setBorderColor(SokuLib::Color::White);
		rect.setFillColor(SokuLib::Color{0xFF, 0xFF, 0xFF, 0xA0});
		rect.setSize(sprite.getSize());
		rect.setPosition(sprite.getPosition());
		rect.draw();
	}
#endif
	if (!otherSprite) {
		avatar.sprite.setMirroring(true, false);
		avatar.sprite.rect.left = 0;
		avatar.sprite.rect.top = 0;
		avatar.sprite.tint = lobbyData->isLocked(avatar) ? SokuLib::Color{0x60, 0x60, 0x60, 0xFF} : SokuLib::Color::White;
		avatar.sprite.draw();
		avatar.sprite.setSize({
			static_cast<unsigned int>(avatar.sprite.rect.width * avatar.scale),
			static_cast<unsigned int>(avatar.sprite.rect.height * avatar.scale)
		});
	} else
		sprite.draw();
	this->_customAvatarName.draw();
	this->_customAvatarRequ.draw();
}

void LobbyMenu::_renderCustomAvatarPreview()
{
	auto &avatar = lobbyData->avatars[this->_loadedSettings.player.avatar];

	// The lobby also draws this sprite, using the current camera zoom.
	const auto sheet = avatar.sprite.texture.getSize();
	avatar.sprite.rect.width = sheet.x / avatar.nbAnimations;
	avatar.sprite.rect.height = sheet.y / 2;
	avatar.sprite.setSize({
		static_cast<unsigned>(avatar.sprite.rect.width * avatar.scale),
		static_cast<unsigned>(avatar.sprite.rect.height * avatar.scale)
	});
	avatar.sprite.tint = SokuLib::Color::White;

	avatar.sprite.setPosition({
		455 - static_cast<int>(avatar.sprite.getSize().x / 2),
		static_cast<int>(285 - avatar.sprite.getSize().y)
	});
#ifdef _DEBUG
	SokuLib::DrawUtils::RectangleShape rect;

	if (debug) {
		rect.setBorderColor(SokuLib::Color::White);
		rect.setFillColor(SokuLib::Color{0xFF, 0xFF, 0xFF, 0xA0});
		rect.setSize(avatar.sprite.getSize());
		rect.setPosition(avatar.sprite.getPosition());
		rect.draw();
	}
#endif
	avatar.sprite.rect.top = 0;
	avatar.sprite.rect.left = this->_showcases[this->_loadedSettings.player.avatar].anim * avatar.sprite.rect.width;
	avatar.sprite.setMirroring(false, false);
	avatar.sprite.draw();
	this->_playerName.setPosition({
		455 - static_cast<int>(this->_playerName.getSize().x / 2),
		20 + static_cast<int>(285 - avatar.sprite.getSize().y)
	});
	this->_playerName.draw();
}
