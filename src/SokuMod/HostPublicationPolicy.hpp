#pragma once
#include "nlohmann/json.hpp"
#include <string>

inline bool hostlistManagesKonni(const std::string &response)
{
	auto root = nlohmann::json::parse(response, nullptr, false);
	return root.is_object() && root.contains("managed_konni") &&
		root["managed_konni"].is_boolean() && root["managed_konni"].get<bool>();
}
