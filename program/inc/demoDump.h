#pragma once

class CMDConsole;
class GameBase;
class PlayerMove;

namespace DemoDump
{
	const char *command(CMDConsole *, int, int argc, const char **argv);
	bool active();
	void finish();

	void beginTick();
	void endTick();
	void clientProcess(GameBase *object);
	void beginMove(GameBase *object, const PlayerMove &move);
	void endMove(GameBase *object);
}
