import os
import sys
import json
import re
from typing import Dict, List, Any, Optional, Union
from fastapi import FastAPI, HTTPException, Header, Query, Depends, Security
from fastapi.security.api_key import APIKeyHeader, APIKeyQuery
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)

from src.engine.rules_engine import RulesEngine
from src.engine.card_resolver import CardResolver
from src.models.deck_optimizer import DeckOptimizerModel
from src.card_store import load_card_db
from src.engine.tcg_match_engine import TCGMatchEngine
from src.match_analysis import SAMPLES, build_report, match_from_state, position_warnings
from src.match_sessions import MatchCookie, MatchSessions
from src.models.match_advisor import ValueNet


# Default API Key configuration (can be overridden by environment variable)
VALID_API_KEYS = {
    os.getenv("POKEMON_TCG_API_KEY", "tcg-live-secret-key-2026"),
    "tcg-pro-api-key-2026",
    "demo-api-key"
}

app = FastAPI(
    title="Pokémon TCG Match Advisor API",
    version="2.1.0",
    description="60-card match simulator, card collection and deck builder, with move advice from a value network trained on simulated matches."
)

# Enable CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
STATIC_DIR = os.path.join(BASE_DIR, "static")
if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR, exist_ok=True)
app.add_middleware(MatchCookie)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Load data assets
CARDS_FILE = os.path.join(BASE_DIR, "data", "cards_dataset.json")
META_FILE = os.path.join(BASE_DIR, "data", "tournament_meta.json")

CARD_DB = load_card_db()

with open(META_FILE, "r", encoding="utf-8") as f:
    META_DB = json.load(f)

# Initialize engines & models
card_resolver = CardResolver(CARD_DB)
rules_engine = RulesEngine(CARD_DB)
deck_optimizer = DeckOptimizerModel(CARD_DB, META_DB)
tcg_match_engine = MatchSessions(lambda: TCGMatchEngine(CARD_DB))
value_net = ValueNet()  # trained by src/train_match_advisor.py

# --- API KEY AUTHENTICATION ---
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
api_key_query = APIKeyQuery(name="api_key", auto_error=False)

def verify_api_key(
    header_key: Optional[str] = Security(api_key_header),
    query_key: Optional[str] = Security(api_key_query),
    authorization: Optional[str] = Header(None)
) -> str:
    # 1. Check X-API-Key header
    if header_key and header_key in VALID_API_KEYS:
        return header_key
    
    # 2. Check query parameter ?api_key=...
    if query_key and query_key in VALID_API_KEYS:
        return query_key

    # 3. Check Authorization: Bearer <key>
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        if token in VALID_API_KEYS:
            return token
        try:
            import src.database as db
            user = db.get_user_by_token(token)
            if user:
                return token
        except Exception:
            pass

    # If key is missing or invalid
    raise HTTPException(
        status_code=401,
        detail="Unauthorized: Missing or invalid API Key. Please provide a valid key via the 'X-API-Key' header, 'Authorization: Bearer <key>', or '?api_key=<key>' query parameter. Default demo key: 'tcg-live-secret-key-2026'"
    )


def get_current_user_optional(
    authorization: Optional[str] = Header(None),
    x_auth_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Optional[Dict[str, Any]]:
    raw_token = None
    if authorization and authorization.startswith('Bearer '):
        raw_token = authorization[7:].strip()
    elif x_auth_token:
        raw_token = x_auth_token.strip()
    elif token:
        raw_token = token.strip()
    if raw_token:
        return db.get_user_by_token(raw_token)
    return None


def require_current_user(
    authorization: Optional[str] = Header(None),
    x_auth_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Dict[str, Any]:
    user = get_current_user_optional(authorization, x_auth_token, token)
    if not user:
        raise HTTPException(status_code=401, detail='Authentication required. Please log in.')
    return user


# --- PYDANTIC SCHEMAS ---
class TurnContext(BaseModel):
    turn_number: int = Field(default=3, description="Current match turn number")
    is_first_turn_of_game: bool = Field(default=False, description="Is this turn 1 of player going first?")
    supporter_played_this_turn: bool = Field(default=False, description="Has a Supporter card been played this turn?")
    energy_attached_this_turn: bool = Field(default=False, description="Has manual energy attachment been used this turn?")
    retreated_this_turn: bool = Field(default=False, description="Has active Pokémon retreated this turn?")
    stadium_in_play: Optional[Union[str, Dict[str, Any]]] = Field(default=None, description="Active Stadium card on board (e.g. 'Artazon')")


class PlayerCardsInput(BaseModel):
    hand_cards: List[Union[str, Dict[str, Any]]] = Field(
        default=["Charizard ex", "Professor's Research", "Basic Fire Energy", "Ultra Ball"],
        description="List of card names or card dicts in player hand"
    )
    active_pokemon: Union[str, Dict[str, Any]] = Field(
        default={"name": "Charmander", "current_hp": 70, "attached_energy": ["Fire"], "turns_in_play": 1},
        description="Our active Pokémon name/dict, HP, and attached energy"
    )
    bench_pokemon: Optional[List[Union[str, Dict[str, Any]]]] = Field(
        default=[{"name": "Pidgey", "current_hp": 60, "attached_energy": []}],
        description="List of our bench Pokémon"
    )
    prizes_remaining: int = Field(default=6, ge=1, le=6, description="Number of Prize cards remaining for us")
    prizes_taken: Optional[int] = Field(default=0, ge=0, le=6, description="Number of Prize cards taken by us")
    deck_count: Optional[int] = Field(default=40, description="Cards remaining in our deck")


class OpponentCardsInput(BaseModel):
    deck_archetype: Optional[str] = Field(default=None, description="Opponent's deck archetype / name")
    active_pokemon: Union[str, Dict[str, Any]] = Field(
        default={"name": "Miraidon ex", "current_hp": 220, "attached_energy": ["Lightning", "Lightning"]},
        description="Opponent's active Pokémon name/dict, current HP, and attached energy"
    )
    bench_pokemon: Optional[List[Union[str, Dict[str, Any]]]] = Field(
        default=[{"name": "Iron Hands ex", "current_hp": 230, "attached_energy": []}],
        description="List of opponent's benched Pokémon"
    )
    prizes_remaining: int = Field(default=6, ge=1, le=6, description="Opponent's Prize cards remaining")
    prizes_taken: Optional[int] = Field(default=0, ge=0, le=6, description="Opponent's Prize cards taken")
    hand_count: Optional[int] = Field(default=5, description="Opponent's current hand size")
    deck_count: Optional[int] = Field(default=42, description="Cards remaining in opponent deck")


class RecommendMoveRequest(BaseModel):
    session_id: Optional[str] = Field(default="live-match-1")
    format: Optional[str] = Field(default="standard")
    our_cards: PlayerCardsInput = Field(default_factory=PlayerCardsInput)
    opponent_cards: OpponentCardsInput = Field(default_factory=OpponentCardsInput)
    turn_context: Optional[TurnContext] = Field(default_factory=TurnContext)
    card_images: Optional[Dict[str, Any]] = Field(default=None, description="Optional card visual embeddings or image data mapping card_id -> embedding")
    mcts_simulations: Optional[int] = Field(default=60, ge=10, le=300, description="How many shuffles of the hidden cards each move is tried in")


class LegacyRecommendRequest(BaseModel):
    session_id: Optional[str] = Field(default="live-match-1")
    format: Optional[str] = Field(default="standard")
    game_state: Optional[Dict[str, Any]] = None
    our_cards: Optional[PlayerCardsInput] = None
    opponent_cards: Optional[OpponentCardsInput] = None
    turn_context: Optional[TurnContext] = None
    mcts_simulations: Optional[int] = Field(default=60, ge=10, le=300)


class DeckOptimizeRequest(BaseModel):
    target_archetype: Optional[str] = Field(default=None, description="Id from /api/v1/meta/decks")
    seed_cards: Optional[List[Dict[str, Any]]] = Field(default=[])


class AnalyzeRequest(BaseModel):
    game_state: Optional[Dict[str, Any]] = None
    our_cards: Optional[PlayerCardsInput] = None
    opponent_cards: Optional[OpponentCardsInput] = None
    turn_context: Optional[TurnContext] = None
    mode: Optional[str] = Field(default="BALANCED", description="Operational mode: FAST, BALANCED, DEEP, or TOURNAMENT")
    simulation_budget: Optional[int] = Field(default=None, description="How many shuffles of the hidden cards each move is tried in")
    search_depth: Optional[int] = Field(default=None, description="Optional override for search depth")
    opponent_strategy: Optional[str] = Field(default=None, description="AGGRESSIVE, DEFENSIVE, PRIZE_RACE, SETUP, or OPTIMAL")



# --- MATCH ADVICE ---
def process_recommendation_inference(game_state: Dict[str, Any], session_id: str, samples: int = 32, mode: str = "BALANCED") -> Dict[str, Any]:
    """Advice for a posted position. Cards that the position does not list are shuffled in at random."""
    try:
        match = match_from_state(tcg_match_engine.current(), game_state)
        warnings = position_warnings(match, game_state)
    except (TypeError, ValueError, KeyError, AttributeError) as e:
        raise HTTPException(status_code=422, detail=f"The match position could not be read: {e}")
    report = build_report(match, value_net, samples=samples, mode=mode)
    return {**report, "warnings": warnings, "session_id": session_id, "turn_summary": turn_summary(game_state), "prize_map_summary": rules_engine.compute_prize_map(game_state)}


def live_match_advice(state: Dict[str, Any], samples: int = 32) -> Dict[str, Any]:
    """Advice for the visitor's own match, on its real decks."""
    report = build_report(tcg_match_engine.current(), value_net, samples=samples)
    return {**report, "session_id": "live-match-60card", "turn_summary": turn_summary(state), "prize_map_summary": rules_engine.compute_prize_map(state)}


def turn_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    player, opponent = state.get("player") or {}, state.get("opponent") or {}
    mine, theirs = player.get("active_spot") or {}, opponent.get("active_spot") or {}
    return {
        "turn_number": state.get("turn_number", 1),
        "our_active": mine.get("name"), "our_active_hp": mine.get("current_hp"), "our_hand_size": len(player.get("hand") or []),
        "opponent_active": theirs.get("name"), "opponent_active_hp": theirs.get("current_hp"),
        "opponent_archetype": opponent.get("archetype", "Opponent Deck"),
    }


# --- API ROUTES ---

@app.get("/api/v1/auth/verify")
def verify_key(api_key: str = Depends(verify_api_key)):
    """Verifies that the provided API key is active and valid."""
    return {
        "status": "authenticated",
        "message": "API Key is valid and active.",
        "api_key_preview": f"{api_key[:6]}...{api_key[-4:]}" if len(api_key) > 10 else "***"
    }


@app.post("/api/v1/recommend-move")
def recommend_move(
    req: RecommendMoveRequest,
    api_key: str = Depends(verify_api_key)
):
    """
    Main Authenticated Endpoint:
    Accepts our card details and opponent deck card details, plays every legal move forward on the match rules,
    and returns the moves ranked by the trained value network.
    """
    our_dict = req.our_cards.model_dump() if hasattr(req.our_cards, "model_dump") else req.our_cards.dict()
    opp_dict = req.opponent_cards.model_dump() if hasattr(req.opponent_cards, "model_dump") else req.opponent_cards.dict()
    ctx_dict = (req.turn_context.model_dump() if hasattr(req.turn_context, "model_dump") else req.turn_context.dict()) if req.turn_context else {}

    game_state = card_resolver.build_game_state(
        our_cards=our_dict,
        opponent_cards=opp_dict,
        turn_context=ctx_dict
    )
    return process_recommendation_inference(
        game_state=game_state,
        session_id=req.session_id or "live-match-1",
        samples=req.mcts_simulations or 60
    )


@app.post("/api/v1/recommend-action")
def recommend_action(
    req: LegacyRecommendRequest,
    api_key: str = Depends(verify_api_key)
):
    """
    Flexible / Legacy Endpoint:
    Accepts either raw 'game_state' or structured 'our_cards' and 'opponent_cards'.
    """
    if req.our_cards and req.opponent_cards:
        our_dict = req.our_cards.model_dump() if hasattr(req.our_cards, "model_dump") else req.our_cards.dict()
        opp_dict = req.opponent_cards.model_dump() if hasattr(req.opponent_cards, "model_dump") else req.opponent_cards.dict()
        ctx_dict = (req.turn_context.model_dump() if hasattr(req.turn_context, "model_dump") else req.turn_context.dict()) if req.turn_context else {}
        game_state = card_resolver.build_game_state(
            our_cards=our_dict,
            opponent_cards=opp_dict,
            turn_context=ctx_dict
        )
    elif req.game_state:
        game_state = req.game_state
    else:
        raise HTTPException(
            status_code=400,
            detail="Must provide either ('our_cards' and 'opponent_cards') or 'game_state'."
        )

    return process_recommendation_inference(
        game_state=game_state,
        session_id=req.session_id or "live-match-1",
        samples=req.mcts_simulations or 60
    )


@app.post("/analyze")
@app.post("/api/v1/analyze")
def analyze_game_state(
    req: AnalyzeRequest,
    api_key: Optional[str] = Security(api_key_header),
    query_key: Optional[str] = Security(api_key_query)
):
    """
    Full report for a position: best move, plan for this turn, chances with their spread,
    the opponent's likely reply and the other moves.
    """
    if req.game_state:
        state = req.game_state
    elif req.our_cards and req.opponent_cards:
        our_dict = req.our_cards.model_dump() if hasattr(req.our_cards, "model_dump") else req.our_cards.dict()
        opp_dict = req.opponent_cards.model_dump() if hasattr(req.opponent_cards, "model_dump") else req.opponent_cards.dict()
        ctx_dict = (req.turn_context.model_dump() if hasattr(req.turn_context, "model_dump") else req.turn_context.dict()) if req.turn_context else {}
        state = card_resolver.build_game_state(
            our_cards=our_dict,
            opponent_cards=opp_dict,
            turn_context=ctx_dict
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Must provide either 'game_state' or ('our_cards' and 'opponent_cards')."
        )

    mode = (req.mode or "BALANCED").upper()
    if mode not in SAMPLES:
        mode = "BALANCED"

    return process_recommendation_inference(state, session_id="analysis", samples=req.simulation_budget or SAMPLES[mode], mode=mode)


@app.get("/api/v1/meta/decks")
def meta_decks():
    """The most played Standard decks with a real tournament list each, and where the numbers come from."""
    return {**META_DB, "archetypes": [{**a, "core_cards": [{**c, "supertype": (CARD_DB.get(c["card_id"]) or {}).get("supertype"), "image": (CARD_DB.get(c["card_id"]) or {}).get("image")} for c in a["core_cards"]]} for a in META_DB["archetypes"]]}


@app.post("/api/v1/optimize-deck")
def optimize_deck(
    req: DeckOptimizeRequest,
    api_key: str = Depends(verify_api_key)
):
    """
    Completes a 60-card deck the way the most similar tournament decks do it.
    """
    result = deck_optimizer.optimize_deck(req.seed_cards, req.target_archetype)
    is_valid, errors = rules_engine.validate_deck(result["deck_list"])
    result["is_valid_standard_deck"] = is_valid
    result["validation_errors"] = errors
    return result


@app.get("/api/v1/cards/all")
def get_all_cards():
    """Returns complete card database with all attacks, HP, types, and abilities."""
    return {
        "status": "success",
        "total_cards": len(CARD_DB),
        "cards": list(CARD_DB.values())
    }


@app.get("/api/v1/cards/search")
def search_cards(
    q: str = Query(..., description="Card name query"),
    limit: int = Query(20, ge=1, le=100)
):
    """Search cards database by name."""
    query_norm = q.lower().strip()
    matches = []
    for cid, card in CARD_DB.items():
        name = card.get("name", "")
        if query_norm in name.lower():
            matches.append(card)
            if len(matches) >= limit:
                break
    return {"query": q, "results_count": len(matches), "cards": matches}


# --- 60-CARD MATCH SIMULATOR SCHEMAS & ENDPOINTS ---
class StartMatchRequest(BaseModel):
    player_deck_id: Optional[str] = Field(default="charizard-fire")
    opp_deck_id: Optional[str] = Field(default="pikachu-lightning")
    deck_slot: Optional[int] = Field(default=None)
    custom_deck_list: Optional[List[Union[str, Dict[str, Any]]]] = Field(default=None)


class InitialPlaceRequest(BaseModel):
    card_name: str
    slot: Optional[str] = "active"


class AttachEnergyRequest(BaseModel):
    card_name: str
    target: Optional[str] = "active"


class BenchPokemonRequest(BaseModel):
    card_name: str
    slot_index: Optional[int] = None


class EvolvePokemonRequest(BaseModel):
    card_name: str
    target: Optional[str] = "active"


class SwitchRetreatRequest(BaseModel):
    bench_slot: int


class PromoteActiveRequest(BaseModel):
    bench_slot: int


class PlayMatchCardRequest(BaseModel):
    card_name: Union[str, Dict[str, Any]]
    target: Optional[str] = None


class AttackMatchRequest(BaseModel):
    attack_name: str
    base_damage: Optional[int] = 0


class SaveUserDeckRequest(BaseModel):
    slot: int
    deck_name: str
    cards: List[str]


class SelectUserDeckRequest(BaseModel):
    slot: int


@app.get("/api/v1/decks/all")
def get_all_decks():
    """Returns competitive 60-card pre-built decks and card lists."""
    return {
        "status": "success",
        "decks": tcg_match_engine.get_meta_decks()
    }


@app.post("/api/v1/match/start")
def start_60card_match(
    req: StartMatchRequest,
    api_key: Optional[str] = Depends(verify_api_key),
    user: Optional[Dict[str, Any]] = Depends(get_current_user_optional)
):
    """Initializes a full 60-card Pokémon TCG match with custom, saved user deck, or archetype deck list."""
    deck_cards = req.custom_deck_list
    if req.deck_slot and not deck_cards:
        # Check if user is logged in
        if user:
            decks = db.get_user_decks(user["id"])
            matching = [d for d in decks if d["slot"] == req.deck_slot]
            if matching and matching[0]["cards"]:
                deck_cards = matching[0]["cards"]

    tcg_match_engine.reset_match(
        player_deck_id=req.player_deck_id or "charizard-fire",
        opp_deck_id=req.opp_deck_id or "random",
        custom_player_deck=deck_cards
    )
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": "success",
        "message": "60-Card Match Initialized. 5 cards dealt to hand.",
        "match_state": state,
        "deck_counts": {
            "player_deck": len(tcg_match_engine.player_deck),
            "player_hand": len(tcg_match_engine.player_hand),
            "player_prizes": len(tcg_match_engine.player_prizes),
            "opp_deck": len(tcg_match_engine.opp_deck),
            "opp_hand": len(tcg_match_engine.opp_hand),
            "opp_prizes": len(tcg_match_engine.opp_prizes)
        },
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/initial-place")
def initial_place_card(
    req: InitialPlaceRequest,
    api_key: str = Depends(verify_api_key)
):
    """Places a Basic Pokémon from 5-card hand into Active or Bench during SETUP."""
    res = tcg_match_engine.place_initial_pokemon(req.card_name, req.slot or "active")
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/place-and-battle")
def place_and_battle_endpoint(
    req: InitialPlaceRequest,
    api_key: str = Depends(verify_api_key)
):
    """Places chosen Pokémon into Active or Bench and immediately starts BATTLE phase."""
    res = tcg_match_engine.place_and_start_battle(req.card_name, req.slot or "active")
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/auto-place")
def auto_place_endpoint(api_key: str = Depends(verify_api_key)):
    """Automatically places 1 Basic Pokémon into Active, up to 3 into Bench, and starts BATTLE."""
    res = tcg_match_engine.auto_place_initial_pokemon()
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/confirm-setup")
def confirm_setup_endpoint(api_key: str = Depends(verify_api_key)):
    """Confirms initial placements and transitions match from SETUP to BATTLE."""
    res = tcg_match_engine.confirm_initial_placement()
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/mulligan")
def mulligan_endpoint(api_key: str = Depends(verify_api_key)):
    """Redraws 5 cards if hand contains no Basic Pokémon."""
    res = tcg_match_engine.mulligan_player_hand()
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/attach-energy")
def attach_energy_endpoint(
    req: AttachEnergyRequest,
    api_key: str = Depends(verify_api_key)
):
    """Attaches an Energy card to Active or Bench Pokémon (once per turn)."""
    res = tcg_match_engine.attach_energy(req.card_name, req.target or "active")
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/bench-pokemon")
def bench_pokemon_endpoint(
    req: BenchPokemonRequest,
    api_key: str = Depends(verify_api_key)
):
    """Places a Basic Pokémon from hand into an empty bench slot (max 3 bench)."""
    res = tcg_match_engine.play_basic_pokemon_to_bench(req.card_name, req.slot_index)
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/evolve")
def evolve_pokemon_endpoint(
    req: EvolvePokemonRequest,
    api_key: str = Depends(verify_api_key)
):
    """Evolves Active or Bench Pokémon using evolves_from rule."""
    res = tcg_match_engine.evolve_pokemon(req.card_name, req.target or "active")
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/retreat")
@app.post("/api/v1/match/switch")
def retreat_switch_endpoint(
    req: SwitchRetreatRequest,
    api_key: str = Depends(verify_api_key)
):
    """Switches Active Pokémon with one of the 3 Bench Pokémon."""
    res = tcg_match_engine.switch_or_retreat(req.bench_slot)
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.post("/api/v1/match/promote-active")
def promote_active_endpoint(
    req: PromoteActiveRequest,
    api_key: str = Depends(verify_api_key)
):
    """Selects a Bench Pokémon to become Active following a knockout."""
    res = tcg_match_engine.promote_bench_to_active(req.bench_slot)
    state = tcg_match_engine.get_game_state_dict()
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log
    }


@app.get("/api/v1/match/legal-actions")
def get_legal_actions_endpoint(api_key: str = Depends(verify_api_key)):
    """Returns currently legal actions calculated from authoritative game state."""
    actions = tcg_match_engine.get_available_legal_actions()
    return {
        "status": "success",
        "turn_number": tcg_match_engine.turn_number,
        "phase": tcg_match_engine.phase,
        "actions_count": len(actions),
        "actions": actions
    }


@app.get("/api/v1/match/state")
def get_match_state(api_key: str = Depends(verify_api_key)):
    """Returns current live 60-card match state with real-time AI guidance."""
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": "success",
        "match_state": state,
        "player_hand_cards": tcg_match_engine.player_hand,
        "player_discard_cards": tcg_match_engine.player_discard,
        "deck_counts": {
            "player_deck": len(tcg_match_engine.player_deck),
            "opp_deck": len(tcg_match_engine.opp_deck)
        },
        "match_log": tcg_match_engine.match_log,
        "winner": tcg_match_engine.winner,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/debug-state")
def set_debug_match_state(req: Dict[str, Any]):
    """Debug endpoint for test harnesses to set in-memory match engine state directly."""
    if "phase" in req:
        tcg_match_engine.phase = req["phase"]
    if "is_player_turn" in req:
        tcg_match_engine.is_player_turn = req["is_player_turn"]
    if "player_active" in req:
        tcg_match_engine.player_active = req["player_active"]
    if "opp_active" in req:
        tcg_match_engine.opp_active = req["opp_active"]
    if "player_bench" in req:
        tcg_match_engine.player_bench = req["player_bench"]
    if "opp_bench" in req:
        tcg_match_engine.opp_bench = req["opp_bench"]
    if "player_hand" in req:
        tcg_match_engine.player_hand = req["player_hand"]
    if "match_log" in req:
        tcg_match_engine.match_log = req["match_log"]
    return {
        "status": "success",
        "match_state": tcg_match_engine.get_game_state_dict()
    }


@app.post("/api/v1/match/draw")
def draw_card_endpoint(api_key: str = Depends(verify_api_key)):
    """Draws a card from the 60-card deck to hand (once per turn)."""
    card = tcg_match_engine.draw_card(is_player=True)
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": "success" if card else "error",
        "drawn_card": card,
        "match_state": state,
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/play")
def play_match_card(
    req: PlayMatchCardRequest,
    api_key: str = Depends(verify_api_key)
):
    """Plays a card from hand based on card type and current match phase."""
    cname = req.card_name
    if isinstance(cname, dict):
        cname = cname.get("name") or cname.get("card_name") or str(cname.get("card_id", ""))
    cname = str(cname)
    meta = tcg_match_engine._get_meta(cname)
    ctype = meta.get("card_type")
    stage = meta.get("stage")

    if tcg_match_engine.phase == "SETUP":
        target = req.target
        if not target:
            target = "active" if tcg_match_engine.player_active is None else "bench"
        result = tcg_match_engine.place_initial_pokemon(cname, target)
    elif ctype == "energy" or "energy" in cname.lower():
        result = tcg_match_engine.attach_energy(cname, req.target or "active")
    elif ctype == "pokemon" and stage in ["Stage 1", "Stage 2"]:
        result = tcg_match_engine.evolve_pokemon(cname, req.target or "active")
    elif ctype == "pokemon" and stage == "Basic":
        if tcg_match_engine.phase == "SETUP":
            target = req.target or ("active" if tcg_match_engine.player_active is None else "bench")
            result = tcg_match_engine.place_initial_pokemon(cname, target)
        elif tcg_match_engine.player_active is None:
            actual_card = tcg_match_engine._find_card_in_player_hand(cname)
            if actual_card:
                tcg_match_engine.player_hand.remove(actual_card)
                tcg_match_engine.player_active = tcg_match_engine._create_pokemon_dict(actual_card, meta)
                tcg_match_engine.match_log.append(f"👑 Placed Basic Pokémon [{tcg_match_engine.player_active['name']}] into ACTIVE slot.")
                result = {"status": "success", "slot": "active", "card": tcg_match_engine.player_active["name"]}
            else:
                result = {"status": "error", "message": f"'{cname}' is not in your hand."}
        else:
            slot_idx = None
            if req.target and any(d in req.target for d in ["0", "1", "2"]):
                slot_idx = int(re.sub(r"[^\d]", "", req.target))
            result = tcg_match_engine.play_basic_pokemon_to_bench(cname, slot_idx)
    elif ctype == "trainer":
        result = tcg_match_engine.play_trainer_card(cname, req.target)
    else:
        result = tcg_match_engine.play_hand_card(cname, req.target)

    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": result.get("status", "success"),
        "result": result,
        "match_state": state,
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/attack")
def attack_match_endpoint(
    req: AttackMatchRequest,
    api_key: str = Depends(verify_api_key)
):
    """Executes active Pokémon attack against opponent active with energy requirement validation."""
    result = tcg_match_engine.execute_attack(req.attack_name, req.base_damage or 0)
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": result.get("status", "success"),
        "attack_result": result,
        "match_state": state,
        "winner": tcg_match_engine.winner,
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/pass-turn")
@app.post("/api/v1/match/end-turn")
def end_turn_endpoint(api_key: str = Depends(verify_api_key)):
    """Passes turn, simulates opponent response, and begins next turn."""
    res = tcg_match_engine.end_turn()
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": "success",
        "turn_number": tcg_match_engine.turn_number,
        "match_state": state,
        "winner": tcg_match_engine.winner,
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.post("/api/v1/match/summon")
def summon_from_deck_endpoint(req: Dict[str, Any] = {}, api_key: str = Depends(verify_api_key)):
    """Summons a basic Pokémon from deck into an empty bench slot."""
    cname = req.get("card_name")
    b_card = tcg_match_engine._extract_basic_from_hand_or_deck([], tcg_match_engine.player_deck)
    if b_card:
        res = tcg_match_engine.play_basic_pokemon_to_bench(b_card)
    else:
        res = {"status": "error", "message": "No Basic Pokémon in deck."}
    state = tcg_match_engine.get_game_state_dict()
    ai_recs = live_match_advice(state)
    return {
        "status": res.get("status", "success"),
        "result": res,
        "match_state": state,
        "match_log": tcg_match_engine.match_log,
        "ai_recommendation": ai_recs
    }


@app.get("/api/v1/deck/analyze-top60")
def analyze_top60_deck():
    """Analyzes dataset and returns the AI-recommended Top 60 Strategic Deck."""
    top60 = tcg_match_engine.recommend_top60_strategic_deck()
    return {
        "status": "success",
        "recommended_deck": top60,
        "total_cards_analyzed": len(CARD_DB)
    }


@app.get("/api/v1/health")
def health_check():
    return {
        "status": "healthy",
        "service": "Pokemon-TCG-AI-Engine",
        "version": "2.1.0",
        "total_cards_indexed": len(CARD_DB),
        "auth_enabled": True,
        "default_demo_api_key": "tcg-live-secret-key-2026"
    }



# --- POKÉMON TCG COLLECTION & PACK OPENING EXTENSIONS ---
import src.database as db
from src.pack_engine import pack_engine
from src.dashboard_template import HTML_DASHBOARD_CONTENT


class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str
    confirm_password: Optional[str] = None


class LoginRequest(BaseModel):
    username_or_email: str
    password: str


class ValidateDeckRequest(BaseModel):
    chosen_cards: List[str]


@app.post('/api/v1/auth/register')
def api_register(req: RegisterRequest):
    if req.confirm_password and req.password != req.confirm_password:
        raise HTTPException(status_code=400, detail='Passwords do not match.')
    try:
        res = db.register_user(req.username, req.email, req.password)
        stats = db.get_user_collection_stats(res['id'])
        return {
            'status': 'success',
            'user': {'id': res['id'], 'username': res['username'], 'email': res['email']},
            'token': res['token'],
            'stats': stats
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post('/api/v1/auth/login')
def api_login(req: LoginRequest):
    try:
        res = db.authenticate_user(req.username_or_email, req.password)
        stats = db.get_user_collection_stats(res['id'])
        return {
            'status': 'success',
            'user': {'id': res['id'], 'username': res['username'], 'email': res['email']},
            'token': res['token'],
            'stats': stats
        }
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.get('/api/v1/auth/me')
def api_me(user: Dict[str, Any] = Depends(require_current_user)):
    stats = db.get_user_collection_stats(user['id'])
    return {'status': 'success', 'user': user, 'stats': stats}


@app.post('/api/v1/auth/logout')
def api_logout(
    authorization: Optional[str] = Header(None),
    x_auth_token: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
):
    raw_token = None
    if authorization and authorization.startswith('Bearer '):
        raw_token = authorization[7:].strip()
    elif x_auth_token:
        raw_token = x_auth_token.strip()
    elif token:
        raw_token = token.strip()
    if raw_token:
        db.logout_session(raw_token)
    return {'status': 'success', 'message': 'Logged out.'}


@app.post('/api/v1/pack/open')
def api_open_pack(user: Dict[str, Any] = Depends(require_current_user)):
    try:
        pack_data = pack_engine.open_pack_for_user(user['id'])
        return pack_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f'Unable to open pack: {str(e)}')


@app.get('/api/v1/pack/history')
def api_pack_history(
    user: Dict[str, Any] = Depends(require_current_user),
    limit: int = Query(20, ge=1, le=100)
):
    history = db.get_user_pack_history(user['id'], limit=limit)
    return {'status': 'success', 'history': history}


@app.get('/api/v1/collection')
def api_get_collection(
    category: Optional[str] = Query('all'),
    stage: Optional[str] = Query('all'),
    rarity: Optional[str] = Query('all'),
    search: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    user: Dict[str, Any] = Depends(require_current_user)
):
    cards = db.get_user_collection(
        user['id'],
        category=category,
        stage=stage,
        rarity=rarity,
        search=search,
        limit=limit,
        offset=offset
    )
    stats = db.get_user_collection_stats(user['id'])
    return {
        'status': 'success',
        'total_owned': stats['total_cards'],
        'cards_count': len(cards),
        'cards': cards,
        'stats': stats
    }


@app.get('/api/v1/collection/stats')
def api_get_collection_stats(user: Dict[str, Any] = Depends(require_current_user)):
    stats = db.get_user_collection_stats(user['id'])
    return {'status': 'success', 'stats': stats}


@app.get('/api/v1/cards/master')
def api_get_master_cards(
    category: Optional[str] = Query('all'),
    stage: Optional[str] = Query('all'),
    rarity: Optional[str] = Query('all'),
    search: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0)
):
    total, cards = db.get_master_cards(
        category=category,
        stage=stage,
        rarity=rarity,
        search=search,
        limit=limit,
        offset=offset
    )
    return {'status': 'success', 'total': total, 'count': len(cards), 'cards': cards}


@app.get('/api/v1/decks/user')
def api_get_user_decks(user: Dict[str, Any] = Depends(require_current_user)):
    """Returns the user's 3 deck slots and active battle deck."""
    decks = db.get_user_decks(user['id'])
    return {'status': 'success', 'decks': decks}


@app.post('/api/v1/decks/user/save')
def api_save_user_deck(
    req: SaveUserDeckRequest,
    user: Dict[str, Any] = Depends(require_current_user)
):
    """Saves up to 60 cards into deck slot 1, 2, or 3."""
    if req.slot not in [1, 2, 3]:
        raise HTTPException(status_code=400, detail='Deck slot must be 1, 2, or 3.')
    if len(req.cards) > 60:
        raise HTTPException(status_code=400, detail='Deck cannot exceed 60 cards.')
    deck = db.save_user_deck(user['id'], req.slot, req.deck_name, req.cards)
    return {'status': 'success', 'message': f"Saved '{req.deck_name}' to slot {req.slot}.", 'deck': deck}


@app.post('/api/v1/decks/user/select')
def api_select_user_deck(
    req: SelectUserDeckRequest,
    user: Dict[str, Any] = Depends(require_current_user)
):
    """Sets a deck slot as the active battle deck."""
    if req.slot not in [1, 2, 3]:
        raise HTTPException(status_code=400, detail='Deck slot must be 1, 2, or 3.')
    res = db.select_active_deck(user['id'], req.slot)
    return {'status': 'success', 'message': f'Slot {req.slot} set as active battle deck.', 'active_deck': res}


@app.get('/api/v1/decks/user/active')
def api_get_active_deck(user: Dict[str, Any] = Depends(require_current_user)):
    """Returns the user's currently active battle deck."""
    deck = db.get_active_deck(user['id'])
    return {'status': 'success', 'active_deck': deck}


@app.post('/api/v1/battle/validate-deck')
def api_validate_deck(
    req: ValidateDeckRequest,
    user: Dict[str, Any] = Depends(require_current_user)
):
    """Validates user deck cards."""
    if len(req.chosen_cards) > 60:
        raise HTTPException(status_code=400, detail='Deck cannot exceed 60 cards.')

    owned_cards = db.get_user_collection(user['id'], limit=1000)
    owned_map = {c['name'].lower(): c for c in owned_cards}

    for name in req.chosen_cards:
        clean = name.lower().strip()
        if clean not in owned_map:
            raise HTTPException(status_code=400, detail=f'You do not own {name}!')
        meta = tcg_match_engine._get_meta(name)
        if len(req.chosen_cards) <= 4 and meta.get("card_type") == "pokemon" and meta.get("stage") != "Basic":
            raise HTTPException(
                status_code=400,
                detail=f"'{name}' is {meta.get('stage', 'an Evolution')}, not a Basic Pokémon! Only Basic Pokémon can be placed into starting field slots."
            )

    return {'status': 'success', 'valid': True, 'chosen_cards': req.chosen_cards}

@app.get("/", response_class=HTMLResponse)
def home():
    response = HTMLResponse(content=HTML_DASHBOARD_CONTENT)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


if __name__ == "__main__":
    import uvicorn
    print("Starting Pokémon TCG AI API server on http://127.0.0.1:8000 ...")
    uvicorn.run("src.api:app", host="127.0.0.1", port=8000, reload=True)
