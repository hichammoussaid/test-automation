import sqlite3
import asyncio
import time
import json
from pathlib import Path
from contextlib import contextmanager
from typing import Optional, Dict, Any, List
from dataclasses import dataclass
from playwright.async_api import async_playwright, Page, Locator


@dataclass
class Config:
    """Configuration centralisée"""
    db_path: str
    base_url: str = "https://huggingface.co"
    headless: bool = False
    screenshot_dir: str = "screenshots"
    default_timeout: int = 5000
    retry_attempts: int = 3
    retry_delay: int = 1000  # ms


class DatabaseManager:
    """Gestionnaire de connexions DB avec context manager"""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
    
    @contextmanager
    def get_connection(self):
        """Context manager pour gérer automatiquement la connexion"""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row  # Accès par nom de colonne
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()


class SelectorManager:
    """Gestion intelligente des sélecteurs avec self-healing"""
    
    SELECTOR_TIMEOUTS = {
        'verification': 2000,
        'interaction': 5000,
        'navigation': 10000
    }
    
    def __init__(self, db_manager: DatabaseManager):
        self.db_manager = db_manager
    
    def _parse_selector(self, variant: str) -> str:
        """Normalise et formate les variantes de sélecteurs"""
        v = variant.strip()
        
        # XPath
        if v.startswith("/") or v.startswith("(/"):
            return f"xpath={v}"
        
        # Déjà formaté (css=, text=, id=, etc.)
        if "=" in v and any(v.startswith(prefix) for prefix in 
                           ["css=", "text=", "id=", "xpath=", "data-testid="]):
            return v
        
        # Par défaut, considérer comme CSS
        return f"css={v}"
    
    async def get_smart_locator(
        self, 
        page: Page, 
        selector_id: str, 
        timeout_type: str = 'interaction'
    ) -> Locator:
        """
        Trouve un locator fonctionnel en testant les variantes
        avec tracking des succès pour apprentissage
        """
        timeout = self.SELECTOR_TIMEOUTS.get(timeout_type, 5000)
        
        with self.db_manager.get_connection() as conn:
            cursor = conn.cursor()
            
            # Récupérer les variantes triées par priorité ET taux de succès
            cursor.execute("""
                SELECT sv.id, sv.xpath_value, sv.priority,
                       COALESCE(ssr.success_count, 0) as successes,
                       COALESCE(ssr.failure_count, 0) as failures
                FROM selector_variants sv
                LEFT JOIN selector_success_rate ssr ON sv.id = ssr.variant_id
                WHERE sv.selector_id = ?
                ORDER BY 
                    CASE WHEN (successes + failures) > 0 
                         THEN CAST(successes AS FLOAT) / (successes + failures)
                         ELSE 0 END DESC,
                    sv.priority ASC
            """, (selector_id,))
            
            variants = cursor.fetchall()
            
            if not variants:
                raise Exception(f"❌ Aucune variante trouvée pour selector_id: {selector_id}")
        
        # Tester chaque variante
        for variant in variants:
            variant_id = variant['id']
            raw_selector = variant['xpath_value']
            formatted_selector = self._parse_selector(raw_selector)
            
            try:
                print(f"🔍 Test variante [{variant_id}]: {formatted_selector}")
                
                locator = page.locator(formatted_selector).first
                await locator.wait_for(state="attached", timeout=timeout)
                
                print(f"✅ Variante fonctionnelle: {formatted_selector}")
                
                # Enregistrer le succès
                self._update_success_rate(variant_id, success=True)
                
                return locator
                
            except Exception as e:
                print(f"⚠️  Variante échouée [{variant_id}]: {str(e)[:100]}")
                self._update_success_rate(variant_id, success=False)
                continue
        
        # Aucune variante n'a fonctionné
        raise Exception(
            f"❌ Aucun sélecteur valide trouvé pour '{selector_id}' "
            f"après {len(variants)} tentatives"
        )
    
    def _update_success_rate(self, variant_id: int, success: bool):
        """Met à jour les statistiques d'utilisation des variantes"""
        with self.db_manager.get_connection() as conn:
            if success:
                conn.execute("""
                    INSERT INTO selector_success_rate (variant_id, success_count, last_used)
                    VALUES (?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(variant_id) DO UPDATE SET
                        success_count = success_count + 1,
                        last_used = CURRENT_TIMESTAMP
                """, (variant_id,))
            else:
                conn.execute("""
                    INSERT INTO selector_success_rate (variant_id, failure_count, last_used)
                    VALUES (?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(variant_id) DO UPDATE SET
                        failure_count = failure_count + 1,
                        last_used = CURRENT_TIMESTAMP
                """, (variant_id,))


class GraphTestEngine:
    """Moteur d'exécution de tests basé sur graphe"""
    
    def __init__(self, config: Config):
        self.config = config
        self.db_manager = DatabaseManager(config.db_path)
        self.selector_manager = SelectorManager(self.db_manager)
        
        # Créer le dossier screenshots
        Path(config.screenshot_dir).mkdir(exist_ok=True)
    
    async def _retry_action(self, action_func, max_attempts: int = None):
        """Réessaie une action en cas d'échec temporaire"""
        max_attempts = max_attempts or self.config.retry_attempts
        
        for attempt in range(max_attempts):
            try:
                return await action_func()
            except Exception as e:
                if attempt == max_attempts - 1:
                    raise
                
                print(f"⚠️  Tentative {attempt + 1}/{max_attempts} échouée, retry...")
                await asyncio.sleep(self.config.retry_delay / 1000)
    
    async def _execute_action(
        self, 
        page: Page, 
        locator: Locator, 
        action_type: str, 
        action_value: Optional[str] = None
    ):
        """Exécute une action avec retry automatique"""
        
        async def perform_action():
            if action_type == "click":
                await locator.click(timeout=self.config.default_timeout)
            
            elif action_type == "fill":
                if not action_value:
                    raise ValueError(f"Action 'fill' requiert une valeur")
                await locator.fill(action_value, timeout=self.config.default_timeout)
            
            elif action_type == "wait":
                wait_time = int(action_value) if action_value else 1000
                await asyncio.sleep(wait_time / 1000)
            
            elif action_type == "press":
                if not action_value:
                    raise ValueError(f"Action 'press' requiert une touche")
                await locator.press(action_value, timeout=self.config.default_timeout)
            
            else:
                raise ValueError(f"Type d'action inconnu: {action_type}")
        
        await self._retry_action(perform_action)
    
    async def run_scenario(self, scenario_name: str) -> Dict[str, Any]:
        """Exécute un scénario de test complet"""
        
        with self.db_manager.get_connection() as conn:
            cursor = conn.cursor()
            
            # Charger le scénario
            cursor.execute("""
                SELECT id, start_node_id, description 
                FROM scenarios 
                WHERE name = ?
            """, (scenario_name,))
            
            scenario = cursor.fetchone()
            if not scenario:
                raise ValueError(f"❌ Scénario '{scenario_name}' introuvable")
            
            scenario_id = scenario['id']
            current_node_id = scenario['start_node_id']
            
            # Initialiser le run
            cursor.execute("""
                INSERT INTO test_runs (scenario_id, status) 
                VALUES (?, 'RUNNING')
            """, (scenario_id,))
            run_id = cursor.lastrowid
            conn.commit()
        
        print(f"\n{'='*60}")
        print(f"🚀 Démarrage du scénario: {scenario_name}")
        print(f"{'='*60}\n")
        
        result = {
            'run_id': run_id,
            'scenario_name': scenario_name,
            'status': 'FAILED',
            'error': None,
            'steps': []
        }
        
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=self.config.headless)
            page = await browser.new_page()
            
            try:
                await page.goto(self.config.base_url)
                print(f"🌐 Navigation vers: {self.config.base_url}\n")
                
                step_count = 0
                
                while current_node_id:
                    step_count += 1
                    
                    with self.db_manager.get_connection() as conn:
                        cursor = conn.cursor()
                        
                        # Charger le nœud
                        cursor.execute("""
                            SELECT name, description 
                            FROM nodes 
                            WHERE id = ?
                        """, (current_node_id,))
                        
                        node = cursor.fetchone()
                        node_name = node['name']
                        
                        print(f"📍 Étape {step_count}: {node_name}")
                        
                        # Charger les actions du nœud
                        cursor.execute("""
                            SELECT selector_id, action_type, action_value 
                            FROM node_actions 
                            WHERE node_id = ? 
                            ORDER BY step_order
                        """, (current_node_id,))
                        
                        actions = cursor.fetchall()
                        
                        # Exécuter chaque action
                        for action in actions:
                            start_time = time.time()
                            sel_id = action['selector_id']
                            act_type = action['action_type']
                            act_val = action['action_value']
                            
                            action_desc = f"{act_type} on {sel_id}"
                            if act_val:
                                action_desc += f" = '{act_val[:20]}...'" if len(act_val) > 20 else f" = '{act_val}'"
                            
                            try:
                                # Obtenir le locator
                                locator = await self.selector_manager.get_smart_locator(
                                    page, sel_id, timeout_type='interaction'
                                )
                                
                                # Exécuter l'action
                                await self._execute_action(page, locator, act_type, act_val)
                                
                                duration = int((time.time() - start_time) * 1000)
                                print(f"   ✅ {action_desc} ({duration}ms)")
                                
                                self._log_step(
                                    run_id, node_name, action_desc, 
                                    'OK', start_time
                                )
                                
                                result['steps'].append({
                                    'node': node_name,
                                    'action': action_desc,
                                    'status': 'OK',
                                    'duration_ms': duration
                                })
                                
                            except Exception as e:
                                duration = int((time.time() - start_time) * 1000)
                                error_msg = str(e)[:200]
                                
                                # Screenshot
                                screenshot_path = (
                                    f"{self.config.screenshot_dir}/"
                                    f"error_{run_id}_{node_name}_{step_count}.png"
                                )
                                await page.screenshot(path=screenshot_path)
                                
                                print(f"   ❌ {action_desc} - {error_msg}")
                                
                                self._log_step(
                                    run_id, node_name, action_desc,
                                    'FAILED', start_time, screenshot_path, error_msg
                                )
                                
                                result['steps'].append({
                                    'node': node_name,
                                    'action': action_desc,
                                    'status': 'FAILED',
                                    'duration_ms': duration,
                                    'error': error_msg,
                                    'screenshot': screenshot_path
                                })
                                
                                raise e
                        
                        # Trouver le nœud suivant
                        cursor.execute("""
                            SELECT to_node_id 
                            FROM transitions 
                            WHERE from_node_id = ?
                        """, (current_node_id,))
                        
                        next_node = cursor.fetchone()
                        current_node_id = next_node['to_node_id'] if next_node else None
                        
                        print()  # Ligne vide entre les nœuds
                
                # Succès !
                with self.db_manager.get_connection() as conn:
                    conn.execute("""
                        UPDATE test_runs 
                        SET status='PASSED', end_time=CURRENT_TIMESTAMP 
                        WHERE id=?
                    """, (run_id,))
                
                result['status'] = 'PASSED'
                print(f"{'='*60}")
                print(f"✅ Scénario '{scenario_name}' réussi !")
                print(f"{'='*60}\n")
                
            except Exception as e:
                error_msg = str(e)
                result['error'] = error_msg
                
                with self.db_manager.get_connection() as conn:
                    conn.execute("""
                        UPDATE test_runs 
                        SET status='FAILED', error_message=?, end_time=CURRENT_TIMESTAMP 
                        WHERE id=?
                    """, (error_msg, run_id))
                
                print(f"{'='*60}")
                print(f"❌ Scénario '{scenario_name}' échoué: {error_msg}")
                print(f"{'='*60}\n")
            
            finally:
                await browser.close()
        
        return result
    
    def _log_step(
        self, 
        run_id: int, 
        node_name: str, 
        action_info: str, 
        status: str, 
        start_time: float, 
        screenshot_path: Optional[str] = None,
        error_message: Optional[str] = None
    ):
        """Enregistre une étape de test avec métadonnées"""
        duration_ms = int((time.time() - start_time) * 1000)
        log_level = "ERROR" if status == "FAILED" else "INFO"
        
        with self.db_manager.get_connection() as conn:
            conn.execute("""
                INSERT INTO test_steps_log 
                (run_id, node_name, action_info, status, duration_ms, 
                 screenshot_path, log_level, error_message, timestamp) 
                VALUES (?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
            """, (run_id, node_name, action_info, status, duration_ms, 
                  screenshot_path, log_level, error_message))


# --- EXEMPLE D'UTILISATION ---
if __name__ == "__main__":
    # Configuration
    config = Config(
        db_path='/Users/hicham/playwright/src/engine.db',
        base_url='https://huggingface.co',
        headless=False,
        screenshot_dir='screenshots',
        retry_attempts=3
    )
    
    # Exécution
    engine = GraphTestEngine(config)
    result = asyncio.run(engine.run_scenario("Connexion HuggingFace"))
    
    # Afficher le résumé
    print("\n📊 RÉSUMÉ:")
    print(f"Status: {result['status']}")
    print(f"Étapes: {len(result['steps'])}")
    if result['error']:
        print(f"Erreur: {result['error']}")