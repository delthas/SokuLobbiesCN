//
// Created by PinkySmile on 10/11/2022.
//

#ifndef SOKULOBBIES_LOBBYDATA_HPP
#define SOKULOBBIES_LOBBYDATA_HPP


#include <map>
#include <atomic>
#include <mutex>
#include <vector>
#include <string>
#include <optional>
#include <filesystem>
#include <SokuLib.hpp>
#include <curl/curl.h>
#include "nlohmann/json.hpp"
#include "RelativeRatings.hpp"
#include "CharacterGameStats.hpp"

#define EMOTE_SIZE 32

class LobbyData {
private:
	struct MemoryStruct {
		std::string body;
	};

	void _loadStats();
	void _loadStatsFile(const std::filesystem::path &path);
	void _clearStats();
	void _loadAvatars();
	void _loadBackgrounds();
	void _loadEmotes();
	void _loadArcades();
	void _loadElevators();
	void _loadAchievements();
	void _loadFlags();

	void _loadFont(SokuLib::SWRFont &font, unsigned size);

	void _grantStatsAchievements();
	void _grantCrashAchievements();
	void _grantDebugAchievements();

	static size_t LobbyData::writeMemoryCallback(void *contents, size_t size, size_t nmemb, void *userp) noexcept;

	std::map<unsigned, SokuLib::SWRFont> _fonts;
	std::unique_ptr<RelativeRatings> _relativeRatings;
	unsigned _achTimer = 0;
	unsigned _animCtr = 0;
	unsigned _anim = 0;
	unsigned _reward = 0;

public:
	// Exclusively checked out by InLobbyMenu, returned on exit. Never alias handles.
	SokuLib::DrawUtils::Texture lobbyMenuTextureCache[6];
	struct Achievement {
		std::string code;
		std::string description;
		std::string name;
		std::string category;
		nlohmann::json requirement;
		std::vector<nlohmann::json> rewards;
		bool awarded;
		bool hidden;
		SokuLib::DrawUtils::Sprite nameSprite;
		SokuLib::DrawUtils::Sprite nameSpriteFull;
		SokuLib::DrawUtils::Sprite nameSpriteTitle;
		SokuLib::DrawUtils::Sprite descSprite;

		Achievement() = default;
	};
	struct Avatar {
		std::string code;
		unsigned short id = 0;
		std::string name;
		float scale = 0;
		SokuLib::DrawUtils::Sprite sprite;
		unsigned accessoriesPlacement = 0;
		unsigned animationsStep = 0;
		unsigned nbAnimations = 0;
		unsigned animationStyle = 0;
		bool hidden = false;
		Achievement *requirement = nullptr;

		Avatar() = default;
	};
	struct Platform {
		SokuLib::Vector2i pos;
		unsigned width;
	};
	struct ArcadePlacement {
		SokuLib::Vector2i pos;
		bool old;
		bool special;
	};
	struct ElevatorLink {
		unsigned elevator;
		unsigned platform;
	};
	struct ElevatorPlacement {
		SokuLib::Vector2i pos;
		std::optional<ElevatorLink> leftLink;
		std::optional<ElevatorLink> rightLink;
		std::optional<ElevatorLink> upLink;
		std::optional<ElevatorLink> downLink;
		unsigned skin;
		bool noIndicator;
		bool hidden;
	};
	enum LayerType {
		LAYERTYPE_IMAGE,
		LAYERTYPE_SYSTEM,
		LAYERTYPE_CLOCK,
	};
	struct Layer {
		bool fireworksSky=false,fireworksSurface=false;
		LayerType type;
		SokuLib::DrawUtils::Sprite *image;
	};
	struct ClockLayer {
		SokuLib::DrawUtils::Sprite *hour;
		SokuLib::DrawUtils::Sprite *minute;
		SokuLib::DrawUtils::Sprite *second;
		SokuLib::Vector2i center;
	};
	struct Background {
		bool rooftopFireworks=false;
		bool daylight = false;
		bool mansionV2 = false;
		unsigned short id = 0;
		SokuLib::Vector2u size;
		std::list<SokuLib::DrawUtils::Sprite> images;
		std::map<SokuLib::DrawUtils::Sprite *, std::filesystem::path> imagePaths;
		std::map<SokuLib::DrawUtils::Sprite *, SokuLib::DrawUtils::Sprite> customImages;
		std::optional<unsigned> loadedBackgroundMode;
		SokuLib::DrawUtils::Sprite simpleBackground;
		std::vector<Layer> layers;
		std::vector<Platform> platforms;
		std::vector<ArcadePlacement> arcades;
		std::vector<ElevatorPlacement> elevators;
		std::optional<ClockLayer> clock;
		int startX;
		int startPlatform;
		Achievement *requirement = nullptr;

		Background() = default;
		Background(const Background &) { assert(false); }
		void prepareCustomImages(unsigned mode);
		SokuLib::DrawUtils::Sprite *imageFor(SokuLib::DrawUtils::Sprite *original);
	};
	static std::filesystem::path customBackgroundFolder(unsigned mode);
	struct Emote {
		unsigned short id = 0;
		std::string filepath;
		std::vector<std::string> alias;
		SokuLib::DrawUtils::Sprite sprite;
		Achievement *requirement = nullptr;

		Emote() = default;
		Emote(const Emote &) { assert(false); }
	};
	struct ArcadeAnimation {
		std::string file;
		SokuLib::DrawUtils::Sprite sprite;
		unsigned tilePerLine;
		SokuLib::Vector2u size;
		unsigned frameRate;
		unsigned frameCount;
		bool loop;

		ArcadeAnimation() = default;
		ArcadeAnimation(const ArcadeAnimation &) { assert(false); }
	};
	struct ArcadeSkin {
		std::string file;
		SokuLib::DrawUtils::Sprite sprite;
		SokuLib::DrawUtils::Sprite overlay;
		SokuLib::DrawUtils::Texture plainTexture;
		SokuLib::Vector2i animationOffsets;
		unsigned frameRate;
		unsigned frameCount;
		Achievement *requirement = nullptr;

		ArcadeSkin() = default;
		ArcadeSkin(const ArcadeSkin &) { assert(false); }
	};
	struct ArcadeData {
		ArcadeAnimation intro;
		ArcadeAnimation select;
		ArcadeAnimation hostlist;
		std::vector<ArcadeAnimation> game;
		std::vector<ArcadeSkin> skins;
	};
	enum DoorOpenAnimation {
		DOOR_OPEN_SLIDE,
		DOOR_OPEN_ROTATE
	};
	struct ElevatorSkin {
		std::string file;
		DoorOpenAnimation anim;
		SokuLib::Vector2i doorOffset;
		SokuLib::DrawUtils::Sprite sprite;
		SokuLib::DrawUtils::TextureRect cage;
		SokuLib::DrawUtils::TextureRect indicator;
		SokuLib::DrawUtils::TextureRect arrow;
		SokuLib::DrawUtils::TextureRect doorLeft;
		SokuLib::DrawUtils::TextureRect doorRight;
		unsigned frameRate;
		unsigned frameCount;
		Achievement *requirement = nullptr;

		ElevatorSkin() = default;
		ElevatorSkin(const ElevatorSkin &) { assert(false); }
	};
	struct AchievementHolder {
		SokuLib::DrawUtils::Sprite getText;
		SokuLib::DrawUtils::Sprite holder;
		SokuLib::DrawUtils::Sprite behindGear;
	};
	bool achievementsLocked = false;
	ArcadeData arcades;
	ArcadeData mansionArcades;
	AchievementHolder achHolder;
	std::vector<Emote> emotes;
	std::vector<Avatar> avatars;
	std::vector<ElevatorSkin> elevators;
	std::vector<Background> backgrounds;
	std::vector<Achievement> achievements;
	std::map<std::string, Emote *> emotesByName;
	std::map<std::string, Avatar *> avatarsByCode;
	std::map<std::string, std::unique_ptr<SokuLib::DrawUtils::Sprite>> flags;
	CharacterGameStats::Counts characterGames;
	std::map<std::string, std::vector<Achievement *>> achievementByRequ;
	std::list<Achievement *> achievementAwardQueue;

	LobbyData();
	~LobbyData();
	bool hasBackground(uint32_t id) const;
	ArcadeData &arcadesFor(uint32_t id);
	std::string httpRequest(const std::string &url, const std::string &method = "GET", const std::string &data = "", long timeoutMs = 20000L, bool useIpv4 = false, const std::atomic_bool *cancel = nullptr, const std::string &bearerToken = "");
	bool isLocked(const Emote &emote);
	bool isLocked(const Avatar &avatar);
	bool isLocked(const Background &background);
	SokuLib::SWRFont &getFont(unsigned size);
	void saveAchievements();
	void saveStats();
	void recordCharacterGame(unsigned char character, bool randomSelection);
	void update();
	void render();
	RelativeRatings &relativeRatings() { return *_relativeRatings; }
};

extern std::unique_ptr<LobbyData> lobbyData;

#endif //SOKULOBBIES_LOBBYDATA_HPP
