import sqlite3
import asyncio
import time
import json
import subprocess
import requests
from pathlib import Path
from contextlib import contextmanager
from typing import Optional, Dict, Any, List, Union
from dataclasses import dataclass
from enum import Enum
from playwright.async_api import async_playwright, Page, Locator


class ActionType(Enum):
    """Types d'actions supportées"""
    # Actions IHM
    CLICK = "click"
    FILL = "fill"
    PRESS = "press"
    SELECT = "select"
    WAIT = "wait"
    
    # Vérifications IHM
    VERIFY_TEXT = "verify_text"
    VERIFY_VALUE = "verify_value"
    VERIFY_VISIBLE = "verify_visible"
    VERIFY_ENABLED = "verify_enabled"
    VERIFY_SELECTED = "verify_selected"
    
    # Actions API
    API_GET = "api_get"
    API_POST = "api_post"
    API_PUT = "api_put"
    API_DELETE = "api_delete"
    
    # Vérifications API
    VERIFY_STATUS = "verify_status"
    VERIFY_JSON = "verify_json"
    VERIFY_HEADER = "verify_header"
    
    # Actions Système
    EXEC_SQL = "exec_sql"
    EXEC_SHELL = "exec_shell"
    
    # Vérifications Système
    VERIFY_SQL_RESULT = "verify_sql_result"
    VERIFY_SHELL_OUTPUT = "verify_shell_output"


@dataclass
class Config:
    """Configuration centralisée"""
    db_path: str
    base_url: str = "https://huggingface.co"
    headless: bool = False
    screenshot_dir: str = "screenshots"
    default_timeout: int = 5000
    retry_attempts: int = 3
    retry_delay: int = 1000
    
    # Configuration API
    api_base_url: Optional[str] = None
    api_headers: Dict[str, str] = None
    api_timeout: int = 30
    
    # Configuration DB externe
    external_db_path: Optional[str] = None
    
    def __post_init__(self):
        if self.api_headers is None:
            self.api_headers = {}


class DatabaseManager:
    """Gestionnaire de connexions DB avec context manager"""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
    
    @contextmanager
    def get_connection(self):
        """Context manager pour gérer automatiquement la connexion"""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()


class VerificationError(Exception):
    """Exception levée lors d'une vérification échouée"""
    pass


class APIExecutor:
    """Exécuteur d'appels API avec vérifications"""
    
    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(config.api_headers)
        
        # Stockage des réponses pour vérifications ultérieures
        self.last_response = None
    
    def execute(self, method: str, endpoint: str, **kwargs) -> requests.Response:
        """Exécute un appel API"""
        url = f"{self.config.api_base_url}{endpoint}" if self.config.api_base_url else endpoint
        
        timeout = kwargs.pop('timeout', self.config.api_timeout)
        
        try:
            response = self.session.request(
                method=method.upper(),
                url=url,
                timeout=timeout,
                **kwargs
            )
            self.last_response = response
            return response
            
        except requests.exceptions.RequestException as e:
            raise Exception(f"API call failed: {str(e)}")
    
    def verify_status(self, expected_status: int):
        """Vérifie le code de statut HTTP"""
        if not self.last_response:
            raise VerificationError("No API response to verify")
        
        actual = self.last_response.status_code
        if actual != expected_status:
            raise VerificationError(
                f"Status code mismatch: expected {expected_status}, got {actual}"
            )
    
    def verify_json(self, json_path: str, expected_value: Any):
        """Vérifie une valeur dans la réponse JSON via JSONPath"""
        if not self.last_response:
            raise VerificationError("No API response to verify")
        
        try:
            data = self.last_response.json()
        except ValueError:
            raise VerificationError("Response is not valid JSON")
        
        # Simple JSONPath: "user.name" ou "items[0].id"
        actual_value = self._get_json_value(data, json_path)
        
        if actual_value != expected_value:
            raise VerificationError(
                f"JSON value mismatch at '{json_path}': "
                f"expected {expected_value}, got {actual_value}"
            )
    
    def verify_header(self, header_name: str, expected_value: str):
        """Vérifie un header de réponse"""
        if not self.last_response:
            raise VerificationError("No API response to verify")
        
        actual = self.last_response.headers.get(header_name)
        if actual != expected_value:
            raise VerificationError(
                f"Header '{header_name}' mismatch: "
                f"expected {expected_value}, got {actual}"
            )
    
    def _get_json_value(self, data: Any, path: str) -> Any:
        """Récupère une valeur via un chemin simple (ex: 'user.name' ou 'items[0].id')"""
        parts = path.replace('[', '.').replace(']', '').split('.')
        
        current = data
        for part in parts:
            if part.isdigit():
                current = current[int(part)]
            else:
                current = current[part]
        
        return current


class SystemExecutor:
    """Exécuteur de commandes système (SQL, Shell)"""
    
    def __init__(self, config: Config):
        self.config = config
        self.last_sql_result = None
        self.last_shell_output = None
    
    def execute_sql(self, query: str, db_path: Optional[str] = None) -> List[Dict]:
        """Exécute une requête SQL"""
        target_db = db_path or self.config.external_db_path
        
        if not target_db:
            raise Exception("No database path configured for SQL execution")
        
        conn = sqlite3.connect(target_db)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        
        try:
            cursor.execute(query)
            
            # Si SELECT, retourner les résultats
            if query.strip().upper().startswith('SELECT'):
                results = [dict(row) for row in cursor.fetchall()]
                self.last_sql_result = results
                return results
            else:
                # Pour INSERT/UPDATE/DELETE
                conn.commit()
                self.last_sql_result = {'affected_rows': cursor.rowcount}
                return [self.last_sql_result]
                
        except Exception as e:
            conn.rollback()
            raise Exception(f"SQL execution failed: {str(e)}")
        finally:
            conn.close()
    
    def execute_shell(self, command: str, shell: bool = True) -> Dict[str, Any]:
        """Exécute une commande shell"""
        try:
            result = subprocess.run(
                command,
                shell=shell,
                capture_output=True,
                text=True,
                timeout=30
            )
            
            output = {
                'returncode': result.returncode,
                'stdout': result.stdout,
                'stderr': result.stderr,
                'success': result.returncode == 0
            }
            
            self.last_shell_output = output
            return output
            
        except subprocess.TimeoutExpired:
            raise Exception("Shell command timed out")
        except Exception as e:
            raise Exception(f"Shell execution failed: {str(e)}")
    
    def verify_sql_result(self, check_type: str, expected: Any):
        """
        Vérifie le résultat SQL
        check_type: 'count', 'value', 'contains', 'empty'
        """
        if self.last_sql_result is None:
            raise VerificationError("No SQL result to verify")
        
        if check_type == 'count':
            actual = len(self.last_sql_result)
            if actual != expected:
                raise VerificationError(f"Row count mismatch: expected {expected}, got {actual}")
        
        elif check_type == 'empty':
            if len(self.last_sql_result) > 0:
                raise VerificationError(f"Expected empty result, got {len(self.last_sql_result)} rows")
        
        elif check_type == 'value':
            # Format: "column_name:expected_value"
            col, val = expected.split(':', 1)
            if not self.last_sql_result:
                raise VerificationError("No rows returned")
            actual = self.last_sql_result[0].get(col)
            if str(actual) != val:
                raise VerificationError(f"{col} mismatch: expected {val}, got {actual}")
    
    def verify_shell_output(self, check_type: str, expected: Any):
        """
        Vérifie la sortie shell
        check_type: 'returncode', 'contains', 'equals'
        """
        if self.last_shell_output is None:
            raise VerificationError("No shell output to verify")
        
        if check_type == 'returncode':
            actual = self.last_shell_output['returncode']
            if actual != int(expected):
                raise VerificationError(
                    f"Return code mismatch: expected {expected}, got {actual}"
                )
        
        elif check_type == 'contains':
            stdout = self.last_shell_output['stdout']
            if expected not in stdout:
                raise VerificationError(f"Output does not contain '{expected}'")
        
        elif check_type == 'equals':
            stdout = self.last_shell_output['stdout'].strip()
            if stdout != expected:
                raise VerificationError(f"Output mismatch: expected '{expected}', got '{stdout}'")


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
        
        if v.startswith("/") or v.startswith("(/"):
            return f"xpath={v}"
        
        if "=" in v and any(v.startswith(prefix) for prefix in 
                           ["css=", "text=", "id=", "xpath=", "data-testid="]):
            return v
        
        return f"css={v}"
    
    async def get_smart_locator(
        self, 
        page: Page, 
        selector_id: str, 
        timeout_type: str = 'interaction'
    ) -> Locator:
        """Trouve un locator fonctionnel en testant les variantes"""
        timeout = self.SELECTOR_TIMEOUTS.get(timeout_type, 5000)
        
        with self.db_manager.get_connection() as conn:
            cursor = conn.cursor()
            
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
        
        for variant in variants:
            variant_id = variant['id']
            raw_selector = variant['xpath_value']
            formatted_selector = self._parse_selector(raw_selector)
            
            try:
                locator = page.locator(formatted_selector).first
                await locator.wait_for(state="attached", timeout=timeout)
                
                self._update_success_rate(variant_id, success=True)
                return locator
                
            except Exception:
                self._update_success_rate(variant_id, success=False)
                continue
        
        raise Exception(f"❌ Aucun sélecteur valide trouvé pour '{selector_id}'")
    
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
    """Moteur d'exécution de tests hybride (IHM + API + Système)"""
    
    def __init__(self, config: Config):
        self.config = config
        self.db_manager = DatabaseManager(config.db_path)
        self.selector_manager = SelectorManager(self.db_manager)
        self.api_executor = APIExecutor(config)
        self.system_executor = SystemExecutor(config)
        
        Path(config.screenshot_dir).mkdir(exist_ok=True)
    
    async def _retry_action(self, action_func, max_attempts: int = None):
        """Réessaie une action en cas d'échec temporaire"""
        max_attempts = max_attempts or self.config.retry_attempts
        
        for attempt in range(max_attempts):
            try:
                return await action_func()
            except VerificationError:
                # Ne pas retry les erreurs de vérification
                raise
            except Exception as e:
                if attempt == max_attempts - 1:
                    raise
                
                await asyncio.sleep(self.config.retry_delay / 1000)
    
    async def _execute_ui_action(
        self, 
        page: Page, 
        action_type: str,
        selector_id: Optional[str],
        action_value: Optional[str]
    ):
        """Exécute une action IHM"""
        
        if action_type == ActionType.WAIT.value:
            wait_time = int(action_value) if action_value else 1000
            await asyncio.sleep(wait_time / 1000)
            return
        
        # Obtenir le locator pour les autres actions
        locator = await self.selector_manager.get_smart_locator(
            page, selector_id, timeout_type='interaction'
        )
        
        if action_type == ActionType.CLICK.value:
            await locator.click(timeout=self.config.default_timeout)
        
        elif action_type == ActionType.FILL.value:
            await locator.fill(action_value, timeout=self.config.default_timeout)
        
        elif action_type == ActionType.PRESS.value:
            await locator.press(action_value, timeout=self.config.default_timeout)
        
        elif action_type == ActionType.SELECT.value:
            await locator.select_option(action_value, timeout=self.config.default_timeout)
        
        # Vérifications IHM
        elif action_type == ActionType.VERIFY_TEXT.value:
            actual = await locator.text_content()
            if action_value not in actual:
                raise VerificationError(f"Text '{action_value}' not found in '{actual}'")
        
        elif action_type == ActionType.VERIFY_VALUE.value:
            actual = await locator.input_value()
            if actual != action_value:
                raise VerificationError(f"Value mismatch: expected '{action_value}', got '{actual}'")
        
        elif action_type == ActionType.VERIFY_VISIBLE.value:
            is_visible = await locator.is_visible()
            expected = action_value.lower() == 'true'
            if is_visible != expected:
                raise VerificationError(f"Visibility mismatch: expected {expected}, got {is_visible}")
        
        elif action_type == ActionType.VERIFY_ENABLED.value:
            is_enabled = await locator.is_enabled()
            expected = action_value.lower() == 'true'
            if is_enabled != expected:
                raise VerificationError(f"Enabled state mismatch: expected {expected}, got {is_enabled}")
        
        elif action_type == ActionType.VERIFY_SELECTED.value:
            # Pour les select/checkbox/radio
            is_checked = await locator.is_checked()
            expected = action_value.lower() == 'true'
            if is_checked != expected:
                raise VerificationError(f"Selected state mismatch: expected {expected}, got {is_checked}")
        
        else:
            raise ValueError(f"Unknown UI action type: {action_type}")
    
    async def _execute_action(
        self,
        page: Optional[Page],
        action_type: str,
        selector_id: Optional[str],
        action_value: Optional[str]
    ):
        """Dispatche l'action vers le bon exécuteur"""
        
        # Actions IHM
        if action_type in [e.value for e in ActionType if e.name.startswith(('CLICK', 'FILL', 'PRESS', 'SELECT', 'WAIT', 'VERIFY_'))]:
            if action_type.startswith('verify_') or action_type in ['click', 'fill', 'press', 'select', 'wait']:
                await self._execute_ui_action(page, action_type, selector_id, action_value)
                return
        
        # Actions API
        if action_type == ActionType.API_GET.value:
            self.api_executor.execute('GET', action_value)
        
        elif action_type == ActionType.API_POST.value:
            endpoint, body = action_value.split('|', 1)
            self.api_executor.execute('POST', endpoint, json=json.loads(body))
        
        elif action_type == ActionType.API_PUT.value:
            endpoint, body = action_value.split('|', 1)
            self.api_executor.execute('PUT', endpoint, json=json.loads(body))
        
        elif action_type == ActionType.API_DELETE.value:
            self.api_executor.execute('DELETE', action_value)
        
        elif action_type == ActionType.VERIFY_STATUS.value:
            self.api_executor.verify_status(int(action_value))
        
        elif action_type == ActionType.VERIFY_JSON.value:
            path, expected = action_value.split('|', 1)
            self.api_executor.verify_json(path, expected)
        
        elif action_type == ActionType.VERIFY_HEADER.value:
            header, expected = action_value.split('|', 1)
            self.api_executor.verify_header(header, expected)
        
        # Actions Système
        elif action_type == ActionType.EXEC_SQL.value:
            self.system_executor.execute_sql(action_value)
        
        elif action_type == ActionType.EXEC_SHELL.value:
            self.system_executor.execute_shell(action_value)
        
        elif action_type == ActionType.VERIFY_SQL_RESULT.value:
            check_type, expected = action_value.split('|', 1)
            self.system_executor.verify_sql_result(check_type, expected)
        
        elif action_type == ActionType.VERIFY_SHELL_OUTPUT.value:
            check_type, expected = action_value.split('|', 1)
            self.system_executor.verify_shell_output(check_type, expected)
        
        else:
            raise ValueError(f"Unknown action type: {action_type}")
    
    async def run_scenario(self, scenario_name: str) -> Dict[str, Any]:
        """Exécute un scénario de test complet"""
        
        with self.db_manager.get_connection() as conn:
            cursor = conn.cursor()
            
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
        
        # Déterminer si on a besoin d'un navigateur
        needs_browser = await self._scenario_needs_browser(scenario_id)
        
        browser = None
        page = None
        
        try:
            if needs_browser:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=self.config.headless)
                    page = await browser.new_page()
                    await page.goto(self.config.base_url)
                    print(f"🌐 Navigation vers: {self.config.base_url}\n")
                    
                    await self._execute_scenario_steps(
                        page, scenario_id, current_node_id, run_id, result
                    )
            else:
                # Scénario sans IHM (API/Système uniquement)
                await self._execute_scenario_steps(
                    None, scenario_id, current_node_id, run_id, result
                )
            
            # Succès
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
            if browser:
                await browser.close()
        
        return result
    
    async def _scenario_needs_browser(self, scenario_id: int) -> bool:
        """Détermine si le scénario nécessite un navigateur"""
        with self.db_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT COUNT(*) as ui_actions
                FROM node_actions na
                JOIN nodes n ON na.node_id = n.id
                JOIN transitions t ON n.id = t.from_node_id OR n.id = t.to_node_id
                JOIN scenarios s ON s.start_node_id = n.id OR s.start_node_id = t.from_node_id
                WHERE s.id = ?
                AND na.action_type IN ('click', 'fill', 'press', 'select', 'verify_text', 'verify_value', 'verify_visible', 'verify_enabled')
            """, (scenario_id,))
            
            count = cursor.fetchone()[0]
            return count > 0
    
    async def _execute_scenario_steps(
        self,
        page: Optional[Page],
        scenario_id: int,
        current_node_id: int,
        run_id: int,
        result: Dict
    ):
        """Exécute les étapes du scénario"""
        step_count = 0
        
        while current_node_id:
            step_count += 1
            
            with self.db_manager.get_connection() as conn:
                cursor = conn.cursor()
                
                cursor.execute("""
                    SELECT name, description 
                    FROM nodes 
                    WHERE id = ?
                """, (current_node_id,))
                
                node = cursor.fetchone()
                node_name = node['name']
                
                print(f"📍 Étape {step_count}: {node_name}")
                
                cursor.execute("""
                    SELECT selector_id, action_type, action_value 
                    FROM node_actions 
                    WHERE node_id = ? 
                    ORDER BY step_order
                """, (current_node_id,))
                
                actions = cursor.fetchall()
                
                for action in actions:
                    start_time = time.time()
                    sel_id = action['selector_id']
                    act_type = action['action_type']
                    act_val = action['action_value']
                    
                    action_desc = f"{act_type}"
                    if sel_id:
                        action_desc += f" on {sel_id}"
                    if act_val:
                        display_val = act_val[:30] + '...' if len(act_val) > 30 else act_val
                        action_desc += f" = '{display_val}'"
                    
                    try:
                        await self._execute_action(page, act_type, sel_id, act_val)
                        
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
                        
                        screenshot_path = None
                        if page:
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
                
                cursor.execute("""
                    SELECT to_node_id 
                    FROM transitions 
                    WHERE from_node_id = ?
                """, (current_node_id,))
                
                next_node = cursor.fetchone()
                current_node_id = next_node['to_node_id'] if next_node else None
                
                print()
    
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


async def setup_database(db_manager: DatabaseManager):
    """Initialise le schéma de la base de données et des données de test"""
    with db_manager.get_connection() as conn:
        # On exécute le schéma SQL fourni
        schema = """
        CREATE TABLE IF NOT EXISTS scenarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
            description TEXT, domaine_fonctionnel TEXT, type_test TEXT,
            ordre_execution INTEGER DEFAULT 0, start_node_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS selectors (id TEXT PRIMARY KEY, description TEXT);
        CREATE TABLE IF NOT EXISTS selector_variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT, selector_id TEXT,
            xpath_value TEXT NOT NULL, priority INTEGER DEFAULT 1,
            FOREIGN KEY (selector_id) REFERENCES selectors(id)
        );
        CREATE TABLE IF NOT EXISTS nodes (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, description TEXT);
        CREATE TABLE IF NOT EXISTS node_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, node_id INTEGER, selector_id TEXT,
            action_type TEXT, action_value TEXT, step_order INTEGER,
            FOREIGN KEY (node_id) REFERENCES nodes(id), FOREIGN KEY (selector_id) REFERENCES selectors(id)
        );
        CREATE TABLE IF NOT EXISTS transitions (from_node_id INTEGER, to_node_id INTEGER);
        CREATE TABLE IF NOT EXISTS test_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scenario_id INTEGER,
            start_time DATETIME DEFAULT CURRENT_TIMESTAMP, end_time DATETIME,
            status TEXT, error_message TEXT
        );
        CREATE TABLE IF NOT EXISTS test_steps_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, node_name TEXT,
            action_info TEXT, status TEXT, duration_ms INTEGER, screenshot_path TEXT,
            log_level TEXT, error_message TEXT, timestamp DATETIME
        );
        CREATE TABLE IF NOT EXISTS selector_success_rate (
            variant_id INTEGER PRIMARY KEY, success_count INTEGER DEFAULT 0,
            failure_count INTEGER DEFAULT 0, last_used DATETIME,
            FOREIGN KEY (variant_id) REFERENCES selector_variants(id)
        );
        """
        conn.executescript(schema)

        # Insertion d'un jeu de données de test (Exemple: Recherche sur HuggingFace)
        conn.execute("INSERT OR IGNORE INTO selectors (id, description) VALUES ('search_bar', 'Barre de recherche')")
        conn.execute("INSERT OR IGNORE INTO selector_variants (selector_id, xpath_value) VALUES ('search_bar', 'input[placeholder*=\"Search\"]')")
        
        conn.execute("INSERT OR IGNORE INTO nodes (id, name, description) VALUES (1, 'Home', 'Page accueil')")
        conn.execute("INSERT OR IGNORE INTO node_actions (node_id, selector_id, action_type, action_value, step_order) VALUES (1, 'search_bar', 'fill', 'GPT-2', 1)")
        conn.execute("INSERT OR IGNORE INTO node_actions (node_id, selector_id, action_type, action_value, step_order) VALUES (1, 'search_bar', 'press', 'Enter', 2)")
        
        conn.execute("INSERT OR IGNORE INTO scenarios (name, start_node_id, type_test) VALUES ('Recherche HF', 1, 'SMOKE')")


async def main():
    # Configuration
    config = Config(
        db_path="/Users/hicham/playwright/src/engine.db",
        base_url="https://huggingface.co",
        headless=False  # Mettre à True pour exécution en arrière-plan
    )

    # Initialisation
    engine = GraphTestEngine(config)
    await setup_database(engine.db_manager)

    # Exécution
    try:
        report = await engine.run_scenario("Connexion HuggingFace")
        print(f"Rapport final: {json.dumps(report, indent=2, ensure_ascii=False)}")
    except Exception as e:
        print(f"Erreur critique: {e}")

if __name__ == "__main__":
    asyncio.run(main())