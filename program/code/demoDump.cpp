#include <charconv>
#include <cstdio>
#include <string>
#include <unordered_map>

#include "sim.h"
#include "simGame.h"
#include "gwMain.h"
#include "simConsoleEvent.h"
#include "netEventManager.h"
#include "fearCSDelegate.h"
#include "fearGlobals.h"
#include "fearPlayerPSC.h"
#include "observerCamera.h"
#include "projectile.h"
#include "turret.h"
#include "vehicle.h"
#include "demoDump.h"

namespace
{
	// Keep just one tick in memory. to_chars is locale independent and
	// produces round-trippable floats, including small pitch/turn deltas.
	struct Json : std::string
	{
		void value(const char *s)
		{
			if(!s)
			{
				append("null");
				return;
			}
			push_back('"');
			for(; *s; ++s)
			{
				unsigned char c = *s;
				if(c < 32 || c >= 128)
				{
					// Original Tribes strings are Windows-1252, not UTF-8.
					wchar_t code = c;
					if(c >= 128 && c < 160)
						MultiByteToWideChar(1252, 0, s, 1, &code, 1);
					char escape[7];
					sprintf(escape, "\\u%04x", unsigned(code));
					append(escape);
				}
				else
				{
					if(c == '"' || c == '\\')
						push_back('\\');
					push_back(c);
				}
			}
			push_back('"');
		}

		void value(bool v) { append(v ? "true" : "false"); }

		template<typename T> void number(T v)
		{
			char buf[48];
			auto result = std::to_chars(buf, buf + sizeof(buf), v);
			const char first = buf[0] == '-' ? buf[1] : buf[0];
			if(result.ec == std::errc() && first >= '0' && first <= '9')
				append(buf, result.ptr);
			else
				append("null"); // non-finite values are not JSON numbers
		}

		void value(int v) { number(v); }
		void value(unsigned v) { number(v); }
		void value(DWORD v) { number(v); }
		void value(float v) { number(v); }
		void value(const Point3F &v)
		{
			push_back('[');
			value(v.x);
			push_back(',');
			value(v.y);
			push_back(',');
			value(v.z);
			push_back(']');
		}

		template<typename T> void field(const char *key, const T &v)
		{
			if(back() != '{')
				push_back(',');
			push_back('"');
			append(key);
			append("\":");
			value(v);
		}
	};

	void writeMove(Json &out, const PlayerMove &m, bool local)
	{
		out.push_back('{');
		out.field("forwardAction", m.forwardAction);
		out.field("backwardAction", m.backwardAction);
		out.field("leftAction", m.leftAction);
		out.field("rightAction", m.rightAction);
		out.field("jetting", m.jetting);
		out.field("jumpAction", m.jumpAction);
		out.field("crouching", m.crouching);
		// PlayerMove::read(full=false) fills these with placeholders.
		if(local)
		{
			out.field("trigger", m.trigger);
			out.field("useItem", m.useItem);
			out.field("turnRot", m.turnRot);
			out.field("pitch", m.pitch);
		}
		out.push_back('}');
	}

	void playerState(Json &out, Player &p, bool local)
	{
		out.field("viewPitch", p.getViewPitch());
		out.field("contact", p.didContact());
		out.field("jetting", p.isJetting());
		out.field("crouching", p.isCrouching());
		out.field("dead", p.dead);
		out.field("animation", p.currentAnimation);
		out.field("mountId", p.mount ? p.mount->getId() : 0);
		if(p.mount)
			out.field("mountPoint", p.mountPoint);
		if(local)
		{
			out.field("traction", p.traction);
			out.field("jumpSurfaceNormal", p.jumpSurfaceNormal);
			out.field("jumpSurfaceLastContact", p.jumpSurfaceLastContact);
			out.field("lastContactCount", p.lastContactCount);
			out.field("rechargeRate", p.getRechargeRate());
		}
		out.append(",\"images\":[");
		for(int i = 0; i < Player::MaxItemImages; ++i)
		{
			const auto &image = p.getItemImageEntry(i);
			if(image.typeId == -1)
				continue;
			if(out.back() != '[')
				out.push_back(',');
			out.push_back('{');
			out.field("slot", i);
			out.field("typeId", image.typeId);
			out.field("state", int(image.state));
			out.field("delay", image.delayTime);
			out.field("ammo", image.ammo);
			out.field("triggerDown", image.triggerDown);
			out.push_back('}');
		}
		out.push_back(']');
	}
}

class DemoWriter
{
	FILE *file;
	const DWORD startTime = cg.currentTime;
	const DWORD interpolateTime = cg.interpolateTime;
	const DWORD predictForwardTime = cg.predictForwardTime;
	const bool checkFocus = GWMain::pMain->checkFocus;
	std::string map, nextMap;
	bool awaitingMission = false;
	bool gotMissionInfo = false;
	bool hasTicks = false;
	Json events, tick;
	// A network update may have already executed this tick's move before
	// the main client loop. Keep the last such step for each surviving ghost.
	std::unordered_map<GameBase *, Json> steps;

	static bool local(GameBase *obj)
	{
		return cg.psc && cg.psc->getControlObject() == obj;
	}

	static void state(Json &out, GameBase *obj)
	{
		out.push_back('{');
		out.field("position", obj->getTransform().p);
		out.field("velocity", obj->getLinearVelocity());
		auto shape = dynamic_cast<ShapeBase *>(obj);
		out.field("rotation", shape ? shape->getRot() : obj->getAngulerPosition());
		if(shape)
		{
			out.field("damage", shape->getDamageLevel());
			out.field("energy", shape->getEnergy());
		}
		if(auto p = dynamic_cast<Player *>(obj))
			playerState(out, *p, local(obj));
		else if(auto v = dynamic_cast<Vehicle *>(obj))
		{
			out.field("speed", v->speed);
			out.field("desiredSpeed", v->desiredSpeed);
			out.field("lift", v->lift);
			out.field("onGround", v->onGround);
			out.field("angularVelocity", v->getAngulerVelocity());
		}
		else if(auto proj = dynamic_cast<Projectile *>(obj))
		{
			out.field("shooterId", proj->m_pShooter ? proj->m_pShooter->getId() : 0);
			out.field("live", proj->m_projectileIsLive);
			out.field("exploded", proj->m_hasExploded);
			out.field("ownerGraceMs", proj->m_ownerGraceMS);
			out.field("remainingMs", int(proj->m_totalTime - proj->m_lastUpdated));
		}
		else if(auto item = dynamic_cast<Item *>(obj))
		{
			out.field("visible", item->isVisible());
			out.field("atRest", item->isAtRest());
			out.field("rotating", item->isRotating());
			out.field("angularVelocity", item->getAngulerVelocity());
		}
		else if(auto t = dynamic_cast<Turret *>(obj))
		{
			out.field("elevation", t->turretElevation);
			out.field("turn", t->turretRotation);
			out.field("state", t->state);
		}
		else if(auto m = dynamic_cast<Moveable *>(obj))
		{
			out.field("pathId", m->pathId);
			out.field("waypoint", m->position.waypoint);
			out.field("pathTime", m->position.time);
			out.field("moveState", int(m->moveState));
		}
		else if(auto cam = dynamic_cast<ObserverCamera *>(obj))
		{
			out.field("mode", cam->mode);
			out.field("orbitId", cam->orbitObject ? cam->orbitObject->getId() : 0);
			out.field("orbitDistance", cam->curOrbitDist);
		}
		out.push_back('}');
	}

	static void before(Json &out, GameBase *obj, const PlayerMove *move)
	{
		out.push_back('{');
		out.field("id", obj->getId());
		out.field("type", obj->getClassName());
		out.field("dataBlockId", obj->getDatFileId());
		out.field("team", obj->getTeam());
		out.field("isLocal", local(obj));
		if(auto data = dynamic_cast<ShapeBase::ShapeBaseData *>(obj->getDatPtr()))
			out.field("shape", data->fileName);
		if(auto p = dynamic_cast<Player *>(obj))
		{
			int client = p->getLastOwnerClient();
			if(!client)
				client = p->getControlClient();
			auto rep = cg.playerManager->findBaseRep(client);
			out.field("clientId", client);
			out.field("name", rep ? rep->name : "");
			if(local(p) && move)
			{
				int index = cg.psc->dumpMoveIndex;
				if(index < cg.psc->moves.size())
					out.field("moveSequence", cg.psc->firstMoveSeq + index);
			}
		}
		if(move)
		{
			out.append(",\"move\":");
			writeMove(out, *move, local(obj));
		}
		else if(dynamic_cast<Player *>(obj))
			out.append(",\"move\":null"); // initial ghost, no move yet
		out.append(",\"before\":");
		state(out, obj);
		out.append(",\"after\":");
	}

	void closeMatch()
	{
		Json end;
		end.append("]");
		end.field("map", map.c_str());
		end.push_back('}');
		fputs(end.c_str(), file);
	}

public:
	explicit DemoWriter(FILE *output) : file(output)
	{
		cg.interpolateTime = cg.predictForwardTime = 0;
		GWMain::pMain->checkFocus = false;
		setvbuf(file, nullptr, _IOFBF, 256 * 1024);
		fputs("{\"matches\":[", file);
	}

	~DemoWriter()
	{
		if(hasTicks)
			closeMatch();
		fputs("]}\n", file);
		bool failed = ferror(file) != 0;
		if(fclose(file) || failed)
			Console->printf("dumpDemo: error writing JSON");
		cg.interpolateTime = interpolateTime;
		cg.predictForwardTime = predictForwardTime;
		GWMain::pMain->checkFocus = checkFocus;
		// Real time can be far behind the accelerated simulation.
		SimGame::get()->setTime(cg.currentTime * 0.001);
	}

	void receive(const SimEvent *event)
	{
		if(event->type == MissionResetEventType)
			awaitingMission = true;
		if(event->type != SimConsoleEventType)
			return;
		auto e = static_cast<const SimConsoleEvent *>(event);
		if(e->argc < 2)
			return;
		// SimConsoleEvent prepends "remote" and inserts the sender at argv[1].
		const char *command = e->argv[0] + 6;
		if(e->argc > 2 && !stricmp(command, "MissionChangeNotify"))
			nextMap = e->argv[2];
		if(e->argc > 2 && !stricmp(command, "MInfo"))
		{
			if(awaitingMission || (!map.empty() && stricmp(map.c_str(), e->argv[2])))
			{
				nextMap = e->argv[2];
				gotMissionInfo = true;
			}
			else
				map = e->argv[2];
		}
		if(!events.empty())
			events.push_back(',');
		events.push_back('{');
		events.field("sender", e->sourceManagerId);
		events.field("command", command);
		events.append(",\"args\":[");
		for(int i = 2; i < e->argc; ++i)
		{
			if(i > 2)
				events.push_back(',');
			events.value(e->argv[i]);
		}
		events.append("]}");
	}

	void beginTick()
	{
		tick.clear();
		tick.append("\n{");
		tick.field("timeMs", cg.currentTime - startTime);
		tick.append(",\"remoteEvals\":[");
		tick.append(events);
		events.clear();
		tick.append("],\"objects\":[");
	}

	void endTick()
	{
		// A reset can be followed only by menus and the end of the recording.
		// Keep those ticks, but don't invent another match for an unloaded map.
		if(gotMissionInfo || (awaitingMission && tick.back() != '['))
		{
			if(hasTicks)
			{
				closeMatch();
				fputc(',', file);
			}
			map = nextMap;
			nextMap.clear();
			awaitingMission = gotMissionInfo = hasTicks = false;
		}
		if(!hasTicks)
			fputs("{\"ticks\":[", file);
		else
			fputc(',', file);
		hasTicks = true;
		tick.append("]}");
		fwrite(tick.data(), 1, tick.size(), file);
		steps.clear();
	}

	void beginMove(GameBase *obj, const PlayerMove &move)
	{
		Json &step = steps[obj];
		step.clear();
		before(step, obj, &move);
	}

	void endMove(GameBase *obj)
	{
		Json &step = steps.at(obj);
		state(step, obj);
		step.push_back('}');
	}

	void clientProcess(GameBase *obj)
	{
		const bool process = obj->getLastProcessTime() != cg.currentTime;
		const bool player = dynamic_cast<Player *>(obj) != nullptr;
		const bool dynamic = player || dynamic_cast<Projectile *>(obj) ||
			dynamic_cast<Vehicle *>(obj) || dynamic_cast<Moveable *>(obj) ||
			dynamic_cast<Item *>(obj) || dynamic_cast<Sensor *>(obj) ||
			dynamic_cast<ObserverCamera *>(obj);
		if(!dynamic)
		{
			if(process)
				obj->clientProcess(cg.currentTime);
			return;
		}

		if(tick.back() != '[')
			tick.push_back(',');
		if(player && process)
			obj->clientProcess(cg.currentTime);
		auto it = steps.find(obj);
		if(it != steps.end())
		{
			tick.append(it->second);
			return;
		}

		before(tick, obj, nullptr);
		if(!player && process)
			obj->clientProcess(cg.currentTime);
		state(tick, obj);
		tick.push_back('}');
	}
};

namespace DemoDump
{
	static DemoWriter *writer;

	const char *command(CMDConsole *console, int, int argc, const char **argv)
	{
		if((argc != 2 && argc != 3) || !cg.csDelegate || active())
		{
			console->printf("dumpDemo(recording.rec [, output.json]) requires an idle client.");
			return "false";
		}
		std::string input = argv[1];
		auto ext = input.rfind('.');
		if(ext == std::string::npos || stricmp(input.c_str() + ext, ".rec") || input.size() >= 256)
		{
			console->printf("dumpDemo: expected a .rec path shorter than 256 bytes");
			return "false";
		}
		std::string output = argc == 3 ? argv[2] : input.substr(0, ext) + ".json";
		if(output.size() < 5 || stricmp(output.c_str() + output.size() - 5, ".json"))
		{
			console->printf("dumpDemo: expected a .json output path");
			return "false";
		}
		Net::CSDelegate *delegate = cg.csDelegate;
		Net::PacketStream::currentTime = cg.currentTime & ~31u;
		if(!delegate->playDemo(input.c_str()) || !cg.packetStream)
		{
			console->printf("dumpDemo: cannot play %s", input.c_str());
			return "false";
		}
		FILE *file = fopen(output.c_str(), "wb");
		if(!file)
		{
			console->printf("dumpDemo: cannot write %s", output.c_str());
			cg.packetStream->endPlayback();
			return "false";
		}
		cg.currentTime &= ~31u;
		writer = new DemoWriter(file);
		cg.packetStream->getEventManager()->onEventReceived = [](const SimEvent *event) {
			if(writer)
				writer->receive(event);
		};
		return "true";
	}

	bool active() { return writer != nullptr; }
	void finish() { delete writer; writer = nullptr; }
	void beginTick() { if(writer) writer->beginTick(); }
	void endTick() { if(writer) writer->endTick(); }
	void clientProcess(GameBase *obj) { writer->clientProcess(obj); }
	void beginMove(GameBase *obj, const PlayerMove &move) { writer->beginMove(obj, move); }
	void endMove(GameBase *obj) { writer->endMove(obj); }
}
