/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerCircleLogic_h
#define __vtkSlicerCircleLogic_h

#include <vtkSlicerMarkupsLogic.h>

#include "vtkSlicerCircleModuleLogicExport.h"

class VTK_SLICER_CIRCLE_MODULE_LOGIC_EXPORT vtkSlicerCircleLogic : public vtkSlicerMarkupsLogic
{
public:
  static vtkSlicerCircleLogic* New();
  vtkTypeMacro(vtkSlicerCircleLogic, vtkSlicerMarkupsLogic);
  void PrintSelf(ostream& os, vtkIndent indent) override;

protected:
  vtkSlicerCircleLogic();
  ~vtkSlicerCircleLogic() override;

  void RegisterNodes() override;

private:
  vtkSlicerCircleLogic(const vtkSlicerCircleLogic&) = delete;
  void operator=(const vtkSlicerCircleLogic&) = delete;
};

#endif
